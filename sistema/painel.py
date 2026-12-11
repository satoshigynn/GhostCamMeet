"""GhostCamMeet.

Cada "conta" abre um Chrome separado (perfil próprio) que usa um vídeo em loop
como câmera no Google Meet. O painel converte o vídeo, guarda a configuração,
abre, organiza e fecha as janelas, e dá a cada conta uma cor e um ícone próprios.
"""
import ctypes
import json
import os
import queue
import random
import re
import shutil
import subprocess
import sys
import threading
import time
import wave
from ctypes import wintypes as wt

NOME = "GhostCamMeet"

CONGELADO = getattr(sys, "frozen", False)  # rodando como executável
if CONGELADO:
    # BASE é a pasta do executável; "sistema" guarda a configuração e o ffmpeg.
    BASE = os.path.dirname(os.path.abspath(sys.executable))
    AQUI = os.path.join(BASE, "sistema")
    os.makedirs(AQUI, exist_ok=True)
    ICONE = os.path.join(getattr(sys, "_MEIPASS", AQUI), "ghostcam.ico")
else:
    AQUI = os.path.dirname(os.path.abspath(__file__))
    BASE = os.path.dirname(AQUI) if os.path.basename(AQUI).lower() == "sistema" else AQUI
    ICONE = os.path.join(AQUI, "ghostcam.ico")
CFG = os.path.join(AQUI, "config.json")
ICONES = os.path.join(AQUI, "icones")
MINIATURAS = os.path.join(AQUI, "miniaturas")
# Cor de cada conta: usada no painel, no ícone da barra de tarefas e na janela do Chrome.
PALETA = ["#DC2626", "#16A34A", "#EA580C", "#9333EA", "#DB2777", "#0D9488", "#CA8A04", "#2563EB"]
CONV = os.path.join(BASE, "convertidos")
PERFIS = os.path.join(BASE, "perfis")
SILENCIO = os.path.join(CONV, "silencio.wav")
MEET = "https://meet.google.com/"
SEM_JANELA = getattr(subprocess, "CREATE_NO_WINDOW", 0)

# nome -> (largura, altura, qualidade jpeg do ffmpeg: menor = melhor)
QUALIDADES = {"360p": (640, 360, 6), "720p": (1280, 720, 5)}
# O Chrome sempre reproduz arquivos MJPEG a 30 quadros por segundo,
# então a conversão precisa gerar 30 fps para manter a velocidade real.
FPS = 30


# ---------------------------------------------------------------- lógica ----

def achar_chrome():
    for raiz in (os.environ.get("ProgramFiles"), os.environ.get("ProgramFiles(x86)"),
                 os.environ.get("LOCALAPPDATA")):
        if raiz:
            caminho = os.path.join(raiz, "Google", "Chrome", "Application", "chrome.exe")
            if os.path.isfile(caminho):
                return caminho
    return shutil.which("chrome")


def achar_ffmpeg():
    local = os.path.join(AQUI, "ffmpeg.exe")
    if os.path.isfile(local):
        return local
    try:
        import imageio_ffmpeg
        return imageio_ffmpeg.get_ffmpeg_exe()
    except Exception:
        return shutil.which("ffmpeg")


def carregar_config():
    cfg = {"link": "", "qualidade": "360p", "tema": "escuro", "contas": []}
    if os.path.isfile(CFG):
        try:
            with open(CFG, encoding="utf-8") as f:
                cfg.update(json.load(f))
        except (OSError, ValueError):
            pass
    if cfg["qualidade"] not in QUALIDADES:
        cfg["qualidade"] = "360p"
    if cfg["tema"] not in tuple(TEMAS):
        cfg["tema"] = "escuro"
    mudou = False
    for conta in cfg["contas"]:
        if conta.get("cor") not in PALETA:
            conta["cor"] = cor_livre(cfg["contas"])
        # Se a pasta do programa ou o vídeo foram renomeados ou movidos, o caminho
        # salvo fica velho: procura o mesmo arquivo dentro da pasta atual.
        video = conta.get("video")
        if video and not os.path.isfile(video):
            achado = procurar_video(conta)
            if achado:
                conta["video"] = achado
                mudou = True
    if mudou:
        try:
            salvar_config(cfg)
        except OSError:
            pass
    return cfg


def procurar_video(conta):
    """Acha o vídeo original de uma conta cujo caminho salvo não existe mais.

    Procura na pasta do programa e nas subpastas dela: primeiro pelo mesmo nome,
    depois por um arquivo com o mesmo tamanho e a mesma data (guardados na
    assinatura), que é o mesmo vídeo com outro nome ou em outro lugar.
    """
    pastas = [BASE]
    try:
        pastas += [os.path.join(BASE, nome) for nome in sorted(os.listdir(BASE))
                   if nome.lower() not in ("perfis", "convertidos", "sistema")
                   and os.path.isdir(os.path.join(BASE, nome))]
    except OSError:
        pass
    nome = os.path.basename(conta.get("video") or "")
    for pasta in pastas:
        if nome and os.path.isfile(os.path.join(pasta, nome)):
            return os.path.join(pasta, nome)
    try:
        tamanho, data = (int(parte) for parte in conta.get("assinatura", "").split("-")[:2])
    except ValueError:
        return None
    for pasta in pastas:
        try:
            nomes = sorted(os.listdir(pasta))
        except OSError:
            continue
        for nome in nomes:
            caminho = os.path.join(pasta, nome)
            try:
                st = os.stat(caminho)
            except OSError:
                continue
            if os.path.isfile(caminho) and st.st_size == tamanho and int(st.st_mtime) == data:
                return caminho
    return None


def cor_livre(contas):
    """Primeira cor da paleta que nenhuma conta usa ainda."""
    usadas = [c.get("cor") for c in contas]
    for cor in PALETA:
        if cor not in usadas:
            return cor
    return PALETA[len(contas) % len(PALETA)]


def salvar_config(cfg):
    tmp = CFG + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(cfg, f, ensure_ascii=False, indent=2)
    os.replace(tmp, CFG)


def normalizar_link(texto):
    """Aceita o link completo ou só o código da reunião (abc-defg-hij)."""
    texto = (texto or "").strip()
    if not texto:
        return MEET
    if re.fullmatch(r"[a-z]{3}-?[a-z]{4}-?[a-z]{3}", texto, re.I):
        return MEET + texto.lower()
    if texto.startswith("meet.google.com/"):
        return "https://" + texto
    if texto.startswith(MEET):
        return texto
    raise ValueError("O link precisa ser do Google Meet (https://meet.google.com/...).")


def arquivo_convertido(conta):
    return os.path.join(CONV, "conta%d.mjpeg" % conta["id"])


def pasta_perfil(conta):
    return os.path.join(PERFIS, "conta%d" % conta["id"])


def assinatura(video, qualidade):
    """Identifica o vídeo + qualidade; muda se o arquivo ou a qualidade mudar."""
    st = os.stat(video)
    return "%d-%d-%s" % (st.st_size, int(st.st_mtime), qualidade)


def estado(conta, qualidade):
    """'sem_video', 'sumiu', 'converter' ou 'pronto'."""
    video = conta.get("video")
    if not video:
        return "sem_video"
    if not os.path.isfile(video):
        # O original sumiu, mas o convertido ainda serve.
        return "pronto" if os.path.isfile(arquivo_convertido(conta)) and conta.get("assinatura") else "sumiu"
    if (os.path.isfile(arquivo_convertido(conta))
            and conta.get("assinatura") == assinatura(video, qualidade)):
        return "pronto"
    return "converter"


def duracao(ffmpeg, video):
    saida = subprocess.run([ffmpeg, "-hide_banner", "-i", video], capture_output=True,
                           text=True, errors="replace", creationflags=SEM_JANELA).stderr
    m = re.search(r"Duration: (\d+):(\d+):(\d+(?:\.\d+)?)", saida)
    if not m:
        return 0.0
    return int(m.group(1)) * 3600 + int(m.group(2)) * 60 + float(m.group(3))


def converter(ffmpeg, origem, destino, qualidade, progresso=None):
    """Converte para MJPEG. progresso(0..100) é chamado durante a conversão."""
    largura, altura, q = QUALIDADES[qualidade]
    os.makedirs(os.path.dirname(destino), exist_ok=True)
    total = duracao(ffmpeg, origem)
    tmp = destino + ".parcial"
    filtro = "scale=%d:%d:force_original_aspect_ratio=increase,crop=%d:%d" % (
        largura, altura, largura, altura)
    proc = subprocess.Popen(
        [ffmpeg, "-hide_banner", "-loglevel", "error", "-y", "-i", origem, "-vf", filtro,
         "-r", str(FPS), "-q:v", str(q), "-an", "-f", "mjpeg", "-progress", "pipe:1", tmp],
        stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, errors="replace",
        creationflags=SEM_JANELA)
    erros = []
    leitor = threading.Thread(target=lambda: erros.append(proc.stderr.read()), daemon=True)
    leitor.start()
    for linha in proc.stdout:
        if progresso and total and linha.startswith("out_time_ms="):
            try:
                feito = int(linha.split("=", 1)[1]) / 1_000_000
            except ValueError:
                continue
            progresso(max(0, min(99, int(feito * 100 / total))))
    proc.wait()
    leitor.join(timeout=5)
    if proc.returncode != 0 or not os.path.isfile(tmp) or os.path.getsize(tmp) == 0:
        if os.path.isfile(tmp):
            os.remove(tmp)
        raise RuntimeError(("".join(erros).strip() or "o ffmpeg falhou")[-300:])
    try:
        os.replace(tmp, destino)
    except OSError:
        os.remove(tmp)
        raise RuntimeError("Feche a janela do Chrome desta conta antes de trocar o vídeo.")
    if progresso:
        progresso(100)


def garantir_silencio():
    """Arquivo de áudio mudo usado como microfone, no lugar do bipe de teste do Chrome."""
    if not os.path.isfile(SILENCIO):
        os.makedirs(CONV, exist_ok=True)
        with wave.open(SILENCIO, "wb") as w:
            w.setnchannels(2)
            w.setsampwidth(2)
            w.setframerate(48000)
            w.writeframes(b"\x00" * (48000 * 2 * 2 * 2))  # 2 segundos
    return SILENCIO


def comando_conta(chrome, conta, link, retangulo=None):
    """retangulo = (x, y, largura, altura) da janela, nas unidades do Chrome."""
    comando = [chrome,
               "--user-data-dir=" + pasta_perfil(conta),
               "--use-fake-device-for-media-stream",
               "--use-file-for-fake-video-capture=" + arquivo_convertido(conta),
               "--use-file-for-fake-audio-capture=" + garantir_silencio(),
               "--no-first-run",
               "--no-default-browser-check"]
    if retangulo:
        comando += ["--window-position=%d,%d" % tuple(retangulo[:2]),
                    "--window-size=%d,%d" % tuple(retangulo[2:])]
    return comando + [normalizar_link(link)]


def preparar_perfil(conta):
    """Deixa o perfil do Chrome da conta pronto antes de abrir.

    Grava nas preferências do perfil a cor da janela e a permissão de câmera e
    microfone para o Meet (a mesma coisa que clicar em "Permitir"). Só deve ser
    chamada com o Chrome dessa conta fechado: aberto, ele regravaria o arquivo.
    """
    arquivo = os.path.join(pasta_perfil(conta), "Default", "Preferences")
    try:
        prefs = {}
        if os.path.isfile(arquivo):
            with open(arquivo, encoding="utf-8") as f:
                prefs = json.load(f)
        antes = json.dumps(prefs, sort_keys=True)

        tema = prefs.setdefault("browser", {}).setdefault("theme", {})
        tema["user_color2"] = (int(conta["cor"][1:], 16) | 0xFF000000) - (1 << 32)  # ARGB com sinal
        tema["color_variant2"] = 3  # variante "vibrante"

        excecoes = (prefs.setdefault("profile", {}).setdefault("content_settings", {})
                    .setdefault("exceptions", {}))
        for tipo in ("media_stream_camera", "media_stream_mic"):
            excecoes.setdefault(tipo, {}).setdefault("https://meet.google.com:443,*", {})["setting"] = 1

        if json.dumps(prefs, sort_keys=True) == antes:
            return
        os.makedirs(os.path.dirname(arquivo), exist_ok=True)
        tmp = arquivo + ".painel"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(prefs, f, ensure_ascii=False, separators=(",", ":"))
        os.replace(tmp, arquivo)
    except (OSError, ValueError, TypeError, AttributeError, KeyError):
        pass  # sem isso a conta abre do mesmo jeito, só pede a permissão e fica sem cor


def abrir_conta(chrome, conta, link, retangulo=None):
    os.makedirs(PERFIS, exist_ok=True)
    preparar_perfil(conta)
    subprocess.Popen(comando_conta(chrome, conta, link, retangulo))


def abrir_minha_camera(chrome, link):
    subprocess.Popen([chrome, normalizar_link(link)])


# ------------------------------------------------------------- miniaturas ----

def arquivo_miniatura(conta):
    return os.path.join(MINIATURAS, "conta%d.jpg" % conta["id"])


def origem_miniatura(conta):
    """(arquivo de onde tirar o quadro, chave que muda quando o vídeo muda) ou (None, None)."""
    video = conta.get("video")
    for marca, caminho in (("o", video), ("c", arquivo_convertido(conta))):
        if caminho and os.path.isfile(caminho):
            st = os.stat(caminho)
            return caminho, "%s|%d|%d" % (marca, st.st_size, int(st.st_mtime))
    return None, None


def gerar_miniatura(ffmpeg, origem, destino):
    """Salva em `destino` um quadro do vídeo (do segundo 1; do início se for curto)."""
    os.makedirs(os.path.dirname(destino), exist_ok=True)
    tmp = destino + ".tmp.jpg"
    for instante in ("1", "0"):
        try:
            subprocess.run(
                [ffmpeg, "-hide_banner", "-loglevel", "error", "-y", "-ss", instante, "-i", origem,
                 "-frames:v", "1", "-update", "1", "-q:v", "3",
                 "-vf", "scale=480:270:force_original_aspect_ratio=increase,crop=480:270", tmp],
                capture_output=True, creationflags=SEM_JANELA, timeout=60)
        except (OSError, subprocess.SubprocessError):
            return False
        if os.path.isfile(tmp) and os.path.getsize(tmp):
            os.replace(tmp, destino)
            return True
    return False


# ------------------------------------------------- ícone de cada conta ----

def desenhar_icone_conta(cor, numero, lado=512):
    """Quadrado arredondado na cor da conta, com o número dela em branco."""
    from PIL import Image, ImageChops, ImageDraw, ImageFilter, ImageFont
    base = tuple(int(cor[i:i + 2], 16) for i in (1, 3, 5))
    clara = tuple(round(c + (255 - c) * 0.22) for c in base)
    escura = tuple(round(c * 0.78) for c in base)
    k = lado / 512
    rampa = Image.linear_gradient("L")
    diagonal = ImageChops.add(rampa, rampa.rotate(90), scale=2).resize((lado, lado), Image.BICUBIC)
    fundo = Image.composite(Image.new("RGB", (lado, lado), escura),
                            Image.new("RGB", (lado, lado), clara), diagonal)
    mascara = Image.new("L", (lado, lado), 0)
    ImageDraw.Draw(mascara).rounded_rectangle(
        (20 * k, 20 * k, lado - 21 * k, lado - 21 * k), 120 * k, fill=255)
    img = Image.new("RGBA", (lado, lado), (0, 0, 0, 0))
    img.paste(fundo, (0, 0), mascara)

    texto = str(numero)
    try:
        fonte = ImageFont.truetype("segoeuib.ttf", round((300 if len(texto) == 1 else 210) * k))
    except OSError:
        fonte = ImageFont.load_default()
    desenho = ImageDraw.Draw(img)
    esq, topo, dir_, baixo = desenho.textbbox((0, 0), texto, font=fonte)
    pos = (lado / 2 - (esq + dir_) / 2, lado / 2 - (topo + baixo) / 2)
    sombra = Image.new("L", (lado, lado), 0)
    ImageDraw.Draw(sombra).text((pos[0], pos[1] + lado * 0.018), texto, font=fonte, fill=110)
    sombra = sombra.filter(ImageFilter.GaussianBlur(lado * 0.016))
    img.alpha_composite(Image.merge("RGBA", (*Image.new("RGB", (lado, lado), (0, 0, 0)).split(), sombra)))
    ImageDraw.Draw(img).text(pos, texto, font=fonte, fill=(255, 255, 255, 255))
    return img


def fazer_icone(caminho, cor, numero):
    os.makedirs(os.path.dirname(caminho), exist_ok=True)
    desenhar_icone_conta(cor, numero).save(
        caminho, sizes=[(16, 16), (20, 20), (24, 24), (32, 32), (40, 40), (48, 48), (64, 64), (256, 256)])


# --------------------------------------------- janelas do Chrome (Windows) ----
# Cada conta roda em um Chrome separado, e todos teriam o mesmo ícone do Chrome.
# O painel troca o ícone das janelas de cada conta pelo ícone colorido com o
# número dela (vale enquanto o painel está aberto), e também move e fecha janelas.

_VISITANTE = ctypes.WINFUNCTYPE(wt.BOOL, wt.HWND, wt.LPARAM)
_user32 = None


def u32():
    """user32 com os tipos declarados (identificadores de janela têm 64 bits)."""
    global _user32
    if _user32 is None:
        u = ctypes.WinDLL("user32", use_last_error=True)
        u.EnumWindows.argtypes = [_VISITANTE, wt.LPARAM]
        u.IsWindowVisible.argtypes = [wt.HWND]
        u.GetWindowTextLengthW.argtypes = [wt.HWND]
        u.GetClassNameW.argtypes = [wt.HWND, wt.LPWSTR, ctypes.c_int]
        u.GetWindowThreadProcessId.argtypes = [wt.HWND, ctypes.POINTER(wt.DWORD)]
        u.GetWindow.argtypes = [wt.HWND, wt.UINT]
        u.GetWindow.restype = wt.HWND
        u.GetWindowLongW.argtypes = [wt.HWND, ctypes.c_int]
        u.IsIconic.argtypes = [wt.HWND]
        u.IsZoomed.argtypes = [wt.HWND]
        u.ShowWindow.argtypes = [wt.HWND, ctypes.c_int]
        u.ShowWindowAsync.argtypes = [wt.HWND, ctypes.c_int]
        u.SetWindowPos.argtypes = [wt.HWND, wt.HWND, ctypes.c_int, ctypes.c_int, ctypes.c_int,
                                   ctypes.c_int, wt.UINT]
        u.SetForegroundWindow.argtypes = [wt.HWND]
        u.PostMessageW.argtypes = [wt.HWND, wt.UINT, wt.WPARAM, wt.LPARAM]
        u.SendMessageTimeoutW.argtypes = [wt.HWND, wt.UINT, wt.WPARAM, wt.LPARAM, wt.UINT, wt.UINT,
                                          ctypes.POINTER(ctypes.c_size_t)]
        u.LoadImageW.argtypes = [wt.HINSTANCE, wt.LPCWSTR, wt.UINT, ctypes.c_int, ctypes.c_int, wt.UINT]
        u.LoadImageW.restype = wt.HANDLE
        u.GetSystemMetrics.argtypes = [ctypes.c_int]
        u.SystemParametersInfoW.argtypes = [wt.UINT, wt.UINT, ctypes.c_void_p, wt.UINT]
        u.FindWindowW.argtypes = [wt.LPCWSTR, wt.LPCWSTR]
        u.FindWindowW.restype = wt.HWND
        u.MonitorFromWindow.argtypes = [wt.HWND, wt.DWORD]
        u.MonitorFromWindow.restype = wt.HANDLE
        u.GetMonitorInfoW.argtypes = [wt.HANDLE, ctypes.c_void_p]
        _user32 = u
    return _user32


def carregar_icone(caminho):
    """Devolve (ícone grande, ícone pequeno) como identificadores do Windows."""
    u = u32()
    tamanhos = (u.GetSystemMetrics(11), u.GetSystemMetrics(49))  # ícone normal e pequeno
    return tuple(u.LoadImageW(None, caminho, 1, t, t, 0x10) for t in tamanhos)


def _mensagem(janela, mensagem, w, l):
    """SendMessage com limite de tempo, para uma janela travada não travar o painel."""
    resultado = ctypes.c_size_t(0)
    u32().SendMessageTimeoutW(janela, mensagem, w, l or 0, 0x0002, 100, ctypes.byref(resultado))
    return resultado.value


def aplicar_icone(janela, grande, pequeno):
    if grande and _mensagem(janela, 0x7F, 1, 0) != grande:  # WM_GETICON: já é o nosso?
        _mensagem(janela, 0x80, 1, grande)                   # WM_SETICON grande
        _mensagem(janela, 0x80, 0, pequeno)                  # WM_SETICON pequeno


def janelas_chrome():
    """Lista (janela, pid) das janelas principais feitas com Chromium.

    "Principal" = visível, com título, sem dona e fora da categoria de janela
    auxiliar: as mesmas que aparecem na barra de tarefas.
    """
    u = u32()
    achadas = []

    @_VISITANTE
    def visitar(janela, _extra):
        if (u.IsWindowVisible(janela) and u.GetWindowTextLengthW(janela)
                and not u.GetWindow(janela, 4)                   # GW_OWNER
                and not u.GetWindowLongW(janela, -20) & 0x80):   # WS_EX_TOOLWINDOW
            classe = ctypes.create_unicode_buffer(64)
            u.GetClassNameW(janela, classe, 64)
            if classe.value == "Chrome_WidgetWin_1":
                pid = wt.DWORD()
                u.GetWindowThreadProcessId(janela, ctypes.byref(pid))
                achadas.append((janela, pid.value))
        return True

    u.EnumWindows(visitar, 0)
    return achadas


def linha_de_comando(pid):
    """Linha de comando de outro processo ('' se não der para ler)."""
    class Texto(ctypes.Structure):
        _fields_ = [("tamanho", wt.USHORT), ("maximo", wt.USHORT), ("dados", ctypes.c_void_p)]

    k, nt = ctypes.windll.kernel32, ctypes.windll.ntdll
    k.OpenProcess.restype = wt.HANDLE
    k.OpenProcess.argtypes = [wt.DWORD, wt.BOOL, wt.DWORD]
    k.CloseHandle.argtypes = [wt.HANDLE]
    nt.NtQueryInformationProcess.argtypes = [wt.HANDLE, ctypes.c_int, ctypes.c_void_p, wt.ULONG,
                                             ctypes.POINTER(wt.ULONG)]
    processo = k.OpenProcess(0x1000, False, pid)  # PROCESS_QUERY_LIMITED_INFORMATION
    if not processo:
        return ""
    try:
        tamanho = wt.ULONG(0)
        nt.NtQueryInformationProcess(processo, 60, None, 0, ctypes.byref(tamanho))
        if not tamanho.value:
            return ""
        area = ctypes.create_string_buffer(tamanho.value)
        if nt.NtQueryInformationProcess(processo, 60, area, tamanho.value, ctypes.byref(tamanho)) != 0:
            return ""
        texto = Texto.from_buffer(area)
        return ctypes.wstring_at(texto.dados, texto.tamanho // 2)
    finally:
        k.CloseHandle(processo)


def conta_do_processo(pid, contas):
    """Id da conta cujo perfil aparece na linha de comando do processo, ou None."""
    comando = linha_de_comando(pid).lower()
    for conta in contas:
        alvo = re.escape("--user-data-dir=" + pasta_perfil(conta).lower()) + r"(?!\d)"
        if re.search(alvo, comando):
            return conta["id"]
    return None


def dpi_bom(valor):
    """Um DPI de tela de verdade: entre 48 e 480 pontos por polegada (96 = tela comum)."""
    return 48.0 <= valor <= 480.0


def dpi_do_windows():
    """Pontos por polegada que o Windows informa para a tela. 96 quando não dá para saber."""
    try:
        u, g = ctypes.WinDLL("user32"), ctypes.WinDLL("gdi32")
        u.GetDC.argtypes, u.GetDC.restype = [wt.HWND], wt.HDC
        u.ReleaseDC.argtypes = [wt.HWND, wt.HDC]
        g.GetDeviceCaps.argtypes = [wt.HDC, ctypes.c_int]
        tela = u.GetDC(None)
        if tela:
            try:
                valor = float(g.GetDeviceCaps(tela, 88))  # LOGPIXELSX
            finally:
                u.ReleaseDC(None, tela)
            if dpi_bom(valor):
                return valor
    except OSError:
        pass
    return 96.0


def area_de_trabalho():
    """(x, y, largura, altura) da tela principal, sem a barra de tarefas."""
    rc = wt.RECT()
    u32().SystemParametersInfoW(0x30, 0, ctypes.byref(rc), 0)  # SPI_GETWORKAREA
    return rc.left, rc.top, rc.right - rc.left, rc.bottom - rc.top


def area_da_janela(janela):
    """(x, y, largura, altura) úteis do monitor em que a janela está, sem a barra de tarefas."""
    class Monitor(ctypes.Structure):
        _fields_ = [("tamanho", wt.DWORD), ("tela", wt.RECT), ("util", wt.RECT), ("marcas", wt.DWORD)]

    u, info = u32(), Monitor()
    info.tamanho = ctypes.sizeof(Monitor)
    monitor = u.MonitorFromWindow(janela, 2)  # 2: o monitor mais próximo, se ela estiver fora de todos
    if not monitor or not u.GetMonitorInfoW(monitor, ctypes.byref(info)):
        return area_de_trabalho()
    return info.util.left, info.util.top, info.util.right - info.util.left, info.util.bottom - info.util.top


def posicoes(total, area, escala=1.0):
    """Retângulos (x, y, largura, altura) para pôr `total` janelas lado a lado.

    Preenche da esquerda para a direita a partir do canto superior esquerdo;
    quando não cabe mais na linha, continua na linha de baixo.
    """
    if total <= 0:
        return []
    x0, y0, largura, altura = area
    w, h = int(640 * escala), int(540 * escala)
    minimo = int(520 * escala)  # o Chrome não deixa a janela ficar mais estreita que isso
    colunas = max(1, min(total, largura // w))
    if colunas < total and largura // minimo >= total:
        colunas, w = total, largura // total  # aperta um pouco para caberem em uma linha só
    linhas = -(-total // colunas)
    h = min(h, max(int(300 * escala), altura // linhas))
    return [(x0 + (n % colunas) * w, y0 + (n // colunas) * h, w, h) for n in range(total)]


def mover_janela(janela, x, y, largura, altura, trazer=False):
    """Põe a janela no retângulo, sem ativá-la; `trazer` também a traz para a frente."""
    u = u32()
    if u.IsIconic(janela) or u.IsZoomed(janela):
        u.ShowWindowAsync(janela, 4)  # restaura sem ativar
    # 0x4000 não espera a janela responder; 0x10 não ativa; 0x04 mantém a ordem das janelas
    u.SetWindowPos(janela, None, x, y, largura, altura, 0x4000 | 0x0010 | (0 if trazer else 0x0004))


def fechar_janela(janela):
    u32().PostMessageW(janela, 0x0010, 0, 0)  # WM_CLOSE: o Chrome fecha e salva o perfil


# -------------------------------------------------------------- interface ----
# Fundo com grade fina, dois clarões e uma rede de nós animada que reage ao mouse; por cima,
# os cartões com os botões. Há dois temas, escuro e claro, escolhidos no topo do painel.


def _rgb(cor):
    return tuple(int(cor[i:i + 2], 16) for i in (1, 3, 5))


def _mistura(base, cor, quanto):
    """A cor `cor` com transparência `quanto` (0 a 1) vista sobre `base`."""
    return "#%02X%02X%02X" % tuple(int(round(b + (c - b) * quanto)) for b, c in zip(_rgb(base), _rgb(cor)))


TEMAS = {
    "escuro": dict(
        ESCURO=True,               # barra de título escura
        FUNDO="#0F172A", CARTAO="#172036", CAMPO="#101829",
        BORDA="#243049",           # linhas divisórias
        BORDA_FORTE="#33425F",     # contorno de botões e campos
        BORDA_CARTAO="#28364F",
        TEXTO="#DCE4F2", TEXTO_FORTE="#F6F8FC", SUAVE="#97A6C0", APAGADO="#5A6883",
        DESTAQUE="#2D6FEE",        # azul dos botões principais (texto branco por cima)
        DESTAQUE_VIVO="#0C57E2",   # o mesmo botão com o mouse em cima (o texto branco segue legível)
        REALCE="#7CB0FF",          # azul para textos e contornos
        VERDE="#4ADE80", AMBAR="#FBBF24", VERMELHO="#F87171",
        TINTA=0.16,                # quanto da cor entra no fundo das etiquetas de estado
        NEUTRO_BG="#252D42",       # fundo dos botões comuns
        SELECAO="#234B9B",         # texto selecionado nos campos
        PRIMARIO_OFF=("#1E386D", "#7F90B2"),  # botão principal desligado: fundo e texto
        SEG_ON=("#1F3C76", "#E3EDFF"),        # opção escolhida (qualidade, tema): fundo e texto
        CLAROES=(("#3B82F6", 0.14), ("#8B5CF6", 0.11)),  # em cima à direita e embaixo à esquerda
        GRADE=("#A9C4F5", 8),      # linhas da grade: cor e força (0 a 255)
        HALO=("#2D6FEE", 0.09),    # brilho em volta dos cartões
        REDE_COR="#6EA8FE", REDE_NO=0.62, REDE_LINHA=0.32,  # nós e linhas da rede: cor e força
        LILAS="#B49CFF", REDE_MOUSE=0.62,                    # o mouse na rede
    ),
    "claro": dict(
        ESCURO=False,
        FUNDO="#EEF2F8", CARTAO="#FFFFFF", CAMPO="#FFFFFF",
        BORDA="#E6EAF1", BORDA_FORTE="#CCD4E2", BORDA_CARTAO="#DCE2ED",
        TEXTO="#1E293B", TEXTO_FORTE="#0F172A", SUAVE="#515F76", APAGADO="#8493AE",
        DESTAQUE="#2563EB", DESTAQUE_VIVO="#1D4ED8", REALCE="#1D4ED8",
        VERDE="#146C37", AMBAR="#954808", VERMELHO="#B91C1C",
        TINTA=0.12,
        NEUTRO_BG="#F4F6FA", SELECAO="#C8D8FA",
        PRIMARIO_OFF=("#DCE6FC", "#3B73EC"), SEG_ON=("#E5ECFD", "#1D4ED8"),
        CLAROES=(("#3B82F6", 0.10), ("#8B5CF6", 0.08)),
        GRADE=("#5B6B84", 12), HALO=("#5B6B8C", 0.10),
        REDE_COR="#2563EB", REDE_NO=0.50, REDE_LINHA=0.26,
        LILAS="#7C3AED", REDE_MOUSE=0.55,
    ),
}

# As cores em uso ficam nestes nomes. usar_tema() preenche todos eles com as do tema escolhido.
ESCURO = FUNDO = CARTAO = CAMPO = BORDA = BORDA_FORTE = BORDA_CARTAO = TEXTO = TEXTO_FORTE = SUAVE = None
APAGADO = DESTAQUE = DESTAQUE_VIVO = REALCE = VERDE = AMBAR = VERMELHO = TINTA = NEUTRO_BG = SELECAO = None
PRIMARIO_OFF = SEG_ON = CLAROES = GRADE = HALO = REDE_COR = REDE_NO = REDE_LINHA = LILAS = REDE_MOUSE = None
VERDE_BG = AMBAR_BG = VERMELHO_BG = INFO_BG = REALCE_BG = ESTILOS = PILULAS = None

F_TEXTO = ("Segoe UI", 10)
F_FORTE = ("Segoe UI Semibold", 10)
F_TITULO = ("Segoe UI Semibold", 12)
F_PEQUENA = ("Segoe UI", 9)
F_PILULA = ("Segoe UI Semibold", 9)
F_TOPO = ("Segoe UI Semibold", 17)

LARGURA = 1000  # largura da janela do painel

# rede de nós do fundo (medidas em pixels a 100% de escala)
REDE_ALCANCE = 150        # dois nós mais próximos que isto ganham uma linha entre eles
REDE_ALCANCE_MOUSE = 200  # o mouse puxa linhas para os nós até esta distância
REDE_EMPURRAO = 130       # e empurra de leve os nós que estiverem mais perto que isto
REDE_NIVEIS = 6           # degraus de brilho das linhas (mais perto = mais forte)


def usar_tema(nome):
    """Passa a usar as cores do tema. O que já está desenhado precisa ser refeito depois."""
    g = globals()
    g.update(TEMAS[nome])
    g.update(
        VERDE_BG=_mistura(CARTAO, VERDE, TINTA), AMBAR_BG=_mistura(CARTAO, AMBAR, TINTA),
        VERMELHO_BG=_mistura(CARTAO, VERMELHO, TINTA), INFO_BG=_mistura(CARTAO, REALCE, TINTA),
        REALCE_BG=_mistura(CARTAO, REALCE, 0.14))  # fundo de botão com o mouse em cima
    g.update(
        # tipo de botão -> estado (normal, com o mouse em cima, desligado) ->
        # (preenchimento, contorno, texto); None = cor do fundo
        ESTILOS={
            "primario": {"n": (DESTAQUE, None, "#FFFFFF"), "h": (DESTAQUE_VIVO, None, "#FFFFFF"),
                         "d": (PRIMARIO_OFF[0], None, PRIMARIO_OFF[1])},
            "secundario": {"n": (NEUTRO_BG, BORDA_FORTE, TEXTO), "h": (REALCE_BG, REALCE, TEXTO_FORTE),
                           "d": (CARTAO, BORDA, APAGADO)},
            "perigo": {"n": (None, None, SUAVE), "h": (VERMELHO_BG, None, VERMELHO),
                       "d": (None, None, _mistura(CARTAO, APAGADO, 0.6))},
            "seg_on": {estado: (SEG_ON[0], REALCE, SEG_ON[1]) for estado in "nhd"},
            "seg_off": {"n": (CARTAO, BORDA_FORTE, SUAVE), "h": (NEUTRO_BG, BORDA_FORTE, TEXTO),
                        "d": (CARTAO, BORDA, APAGADO)},
        },
        # estado da conta -> (texto, cor do texto, fundo) da etiqueta
        PILULAS={
            "sem_video": ("Sem vídeo", SUAVE, NEUTRO_BG),
            "sumiu": ("Vídeo não encontrado", VERMELHO, VERMELHO_BG),
            "converter": ("Precisa converter", AMBAR, AMBAR_BG),
            "pronto": ("Pronto", VERDE, VERDE_BG),
        })


usar_tema("escuro")


def desenhar_fundo(largura, altura, cartoes, k=1.0):
    """Fundo da janela nas cores do tema: dois clarões, grade fina e os cartões com um halo.

    cartoes: retângulos (x0, y0, x1, y1). Devolve uma imagem RGB do tamanho da janela.
    """
    from PIL import Image, ImageDraw, ImageFilter, ImageOps
    img = Image.new("RGB", (largura, altura), _rgb(FUNDO))

    def clarao(cor, cx, cy, rx, ry, forca):
        # mais forte no centro; some a 60% do raio de uma elipse rx x ry
        bola = ImageOps.invert(Image.radial_gradient("L")).point(
            lambda v: int(255 * forca * max(0.0, 1 - (255 - v) / 255 / 0.6)))
        bola = bola.resize((int(2 * rx), int(2 * ry)), Image.BILINEAR)
        img.paste(Image.new("RGB", bola.size, _rgb(cor)), (int(cx - rx), int(cy - ry)), bola)

    (cor1, forca1), (cor2, forca2) = CLAROES
    clarao(cor1, largura * 0.82, altura * -0.12, 900 * k, 520 * k, forca1)   # em cima, à direita
    clarao(cor2, largura * 0.08, altura * 1.12, 760 * k, 520 * k, forca2)    # embaixo, à esquerda

    passo = max(8, int(round(34 * k)))
    cor_grade, forca_grade = GRADE
    grade = Image.new("L", (largura, altura), 0)
    traco = ImageDraw.Draw(grade)
    for x in range(0, largura, passo):
        traco.line((x, 0, x, altura), fill=forca_grade)
    for y in range(0, altura, passo):
        traco.line((0, y, largura, y), fill=forca_grade)
    img.paste(Image.new("RGB", img.size, _rgb(cor_grade)), (0, 0), grade)

    raio, borda = int(round(12 * k)), max(1, int(round(k)))

    def placa(w, h, r):
        m = Image.new("L", (w * 4, h * 4), 0)
        ImageDraw.Draw(m).rounded_rectangle((0, 0, w * 4 - 1, h * 4 - 1), r * 4, fill=255)
        return m.reduce(4)

    placas = [(x0, y0, placa(x1 - x0, y1 - y0, raio),
               placa(x1 - x0 - 2 * borda, y1 - y0 - 2 * borda, max(0, raio - borda)))
              for x0, y0, x1, y1 in cartoes]
    halo = Image.new("L", (largura, altura), 0)
    for x0, y0, fora, _dentro in placas:
        halo.paste(fora, (x0, y0))
    cor_halo, forca_halo = HALO
    halo = halo.filter(ImageFilter.GaussianBlur(16 * k)).point(lambda v: int(v * forca_halo))
    img.paste(Image.new("RGB", img.size, _rgb(cor_halo)), (0, 0), halo)
    for x0, y0, fora, dentro in placas:
        img.paste(Image.new("RGB", fora.size, _rgb(BORDA_CARTAO)), (x0, y0), fora)
        img.paste(Image.new("RGB", dentro.size, _rgb(CARTAO)), (x0 + borda, y0 + borda), dentro)
    return img


def main(ao_iniciar=None):
    import tkinter as tk
    from tkinter import filedialog, messagebox
    from tkinter import font as tkfont
    from PIL import Image, ImageDraw, ImageTk
    from PIL import IcoImagePlugin, JpegImagePlugin  # noqa: F401  (formatos usados; garante no executável)

    try:  # uma janela só: se já estiver aberto, traz a janela existente para a frente
        nucleo = ctypes.WinDLL("kernel32", use_last_error=True)
        nucleo.CreateMutexW(None, False, "GhostCamMeet.Painel")
        if ctypes.get_last_error() == 183:  # ERROR_ALREADY_EXISTS
            janela = u32().FindWindowW(None, NOME)
            if janela:
                u32().ShowWindow(janela, 9)
                u32().SetForegroundWindow(janela)
            return
    except Exception:
        pass

    try:  # nitidez em telas com escala e ícone próprio na barra de tarefas
        ctypes.windll.shcore.SetProcessDpiAwareness(1)
        ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID("GhostCamMeet.Painel")
    except Exception:
        pass

    raiz = tk.Tk()
    raiz.withdraw()
    # Todas as medidas do painel saem deste número. De vez em quando o Tk informa um DPI
    # sem sentido na hora de abrir (a tela trocando de resolução, o driver de vídeo
    # reiniciando, uma sessão remota): a janela nasceria do tamanho de nada — um risco de
    # barra de título, como se não tivesse aberto. Nessa hora vale o DPI do Windows, e o
    # Tk passa a usar o mesmo, porque as fontes são dadas em pontos e dependem dele.
    dpi = raiz.winfo_fpixels("1i")
    if not dpi_bom(dpi):
        dpi = dpi_do_windows()
        raiz.tk.call("tk", "scaling", dpi / 72.0)
    escala = dpi / 96.0

    def px(n):
        return int(round(n * escala))

    medir = {nome: tkfont.Font(font=fonte) for nome, fonte in (
        ("texto", F_TEXTO), ("titulo", F_TITULO), ("pequena", F_PEQUENA), ("pilula", F_PILULA),
        ("topo", F_TOPO))}

    MINI = (px(88), px(50))      # miniatura do vídeo na linha da conta
    PREVIA = (px(400), px(225))  # prévia maior, ao passar o mouse
    MOLDURA = px(40)             # barra de título mais as bordas da janela, por alto
    formas = {}

    def forma(w, h, raio, cor, contorno=None):
        """Retângulo arredondado suavizado (desenhado em 4x e reduzido)."""
        chave = (w, h, raio, cor, contorno)
        if chave not in formas:
            s = 4
            img = Image.new("RGBA", (w * s, h * s), (0, 0, 0, 0))
            ImageDraw.Draw(img).rounded_rectangle(
                (0, 0, w * s - 1, h * s - 1), raio * s, fill=cor, outline=contorno,
                width=max(1, px(1)) * s if contorno else 0)
            formas[chave] = ImageTk.PhotoImage(img.resize((w, h), Image.LANCZOS))
        return formas[chave]

    def arredondada(img, w, h, raio):
        """Foto reduzida para w x h com os cantos arredondados."""
        s = 4
        mascara = Image.new("L", (w * s, h * s), 0)
        ImageDraw.Draw(mascara).rounded_rectangle((0, 0, w * s - 1, h * s - 1), raio * s, fill=255)
        saida = img.resize((w, h), Image.LANCZOS).convert("RGBA")
        saida.putalpha(mascara.resize((w, h), Image.LANCZOS))
        return ImageTk.PhotoImage(saida)

    def caber(texto, fonte, largura):
        """O texto encurtado no meio (com "…") até caber na largura, em pixels."""
        if fonte.measure(texto) <= largura:
            return texto
        sobra = len(texto)
        while sobra > 2:
            sobra -= 1
            tentativa = texto[:(sobra + 1) // 2] + "…" + texto[len(texto) - sobra // 2:]
            if fonte.measure(tentativa) <= largura:
                return tentativa
        return "…"

    def vestir_barra():
        """Barra de título e borda da janela nas cores do tema (as cores valem no Windows 11)."""
        try:
            moldura = wt.HWND(int(raiz.wm_frame(), 16))
            definir = ctypes.windll.dwmapi.DwmSetWindowAttribute
            definir.argtypes = [wt.HWND, wt.DWORD, ctypes.c_void_p, wt.DWORD]

            def bgr(cor):
                r, g, b = _rgb(cor)
                return r | g << 8 | b << 16

            for atributo, valor in ((20, int(ESCURO)), (35, bgr(FUNDO)), (36, bgr(TEXTO)),
                                    (34, bgr(BORDA_CARTAO))):
                v = ctypes.c_uint(valor)
                definir(moldura, atributo, ctypes.byref(v), 4)
            # 0x20 manda o Windows refazer a moldura (os botões da barra mudam de cor com o tema);
            # 0x01, 0x02, 0x04 e 0x10: sem mudar o tamanho, o lugar ou a ordem e sem ativar a janela
            u32().SetWindowPos(moldura, None, 0, 0, 0, 0, 0x0037)
        except Exception:
            pass

    class Botao(tk.Label):
        def __init__(self, pai, texto, comando, tipo="secundario", altura=34, margem=16,
                     largura=None, fonte=F_FORTE):
            super().__init__(pai, bg=CARTAO, bd=0, compound="center", font=fonte)
            self.comando, self.tipo = comando, tipo
            self.altura, self.margem, self.largura = altura, margem, largura
            self.medidor = tkfont.Font(font=fonte)
            self.texto, self.ativo, self.dentro = texto, True, False
            self.bind("<Enter>", lambda _e: self.passar(True))
            self.bind("<Leave>", lambda _e: self.passar(False))
            self.bind("<ButtonRelease-1>", self.clicar)
            self.desenhar()

        def passar(self, dentro):
            self.dentro = dentro
            self.desenhar()

        def clicar(self, evento):
            if self.ativo and 0 <= evento.x <= self.winfo_width() and 0 <= evento.y <= self.winfo_height():
                self.comando()

        def definir(self, texto=None, ativo=None, tipo=None):
            if texto is not None:
                self.texto = texto
            if ativo is not None:
                self.ativo = ativo
            if tipo is not None:
                self.tipo = tipo
            self.desenhar()

        def desenhar(self):
            cor, contorno, cor_texto = ESTILOS[self.tipo][
                "d" if not self.ativo else "h" if self.dentro else "n"]
            w = px(self.largura) if self.largura else self.medidor.measure(self.texto) + 2 * px(self.margem)
            self.config(image=forma(w, px(self.altura), px(8), cor or self["bg"], contorno),
                        text=self.texto, fg=cor_texto,
                        cursor="hand2" if self.ativo else "arrow")

    def pintar_pilula(rotulo, texto, cor, fundo):
        texto = "●  " + texto
        h = px(24)
        rotulo.config(image=forma(medir["pilula"].measure(texto) + px(22), h, h // 2, fundo),
                      text=texto, fg=cor)

    def campo(pai, variavel):
        """Campo de texto com contorno. Devolve a moldura, o campo e a altura do conjunto."""
        moldura = tk.Frame(pai, bg=BORDA_FORTE)
        dentro = tk.Frame(moldura, bg=CAMPO)
        dentro.pack(fill="both", expand=True, padx=px(1), pady=px(1))
        entrada = tk.Entry(dentro, textvariable=variavel, relief="flat", bd=0, font=F_TEXTO,
                           bg=CAMPO, fg=TEXTO_FORTE, insertbackground=REALCE,
                           selectbackground=SELECAO, selectforeground=TEXTO_FORTE)
        entrada.pack(fill="x", padx=px(12), pady=px(9))
        entrada.bind("<FocusIn>", lambda _e: moldura.config(bg=REALCE))
        entrada.bind("<FocusOut>", lambda _e: moldura.config(bg=BORDA_FORTE))
        return moldura, entrada, entrada.winfo_reqheight() + 2 * px(9) + 2 * px(1)

    class Rede:
        """Rede de nós do fundo: pontos que vagam devagar, ligam-se aos vizinhos próximos e
        reagem ao mouse (ele puxa linhas para os nós em volta e os empurra de leve)."""

        def __init__(self, tela):
            self.tela = tela
            self.w = self.h = 1
            self.nos = []    # cada nó: [x, y, velocidade x, velocidade y, raio, desenho]
            self.elos = {}   # (i, j) -> [linha, nível de brilho]
            # as linhas são criadas de uma vez e reaproveitadas a cada quadro
            self.livres = [tela.create_line(0, 0, 0, 0, state="hidden", tags="rede") for _ in range(480)]
            self.fios = [tela.create_line(0, 0, 0, 0, state="hidden", tags="rede") for _ in range(48)]
            self.fios_usados = 0
            self.com_mouse = False  # o último quadro desenhou o mouse
            self.ponteiro, self.mexeu = None, 0.0  # posição do mouse e quando ele se mexeu por último
            self.ponto = tela.create_oval(0, 0, 0, 0, width=0, state="hidden", tags="rede")
            self.antes = time.perf_counter()
            self.pintar()

        def pintar(self):
            """Põe na rede as cores do tema em uso."""
            niveis = range(REDE_NIVEIS + 1)
            self.cor_elo = [_mistura(FUNDO, REDE_COR, REDE_LINHA * n / REDE_NIVEIS) for n in niveis]
            self.cor_fio = [_mistura(FUNDO, LILAS, REDE_MOUSE * n / REDE_NIVEIS) for n in niveis]
            self.cor_no = _mistura(FUNDO, REDE_COR, REDE_NO)
            self.tela.itemconfigure(self.ponto, fill=LILAS)
            for no in self.nos:
                self.tela.itemconfigure(no[5], fill=self.cor_no)
            for linha, nivel in self.elos.values():
                self.tela.itemconfigure(linha, fill=self.cor_elo[nivel])

        def ajustar(self, w, h):
            """Quantidade de nós de acordo com o tamanho da janela."""
            self.w, self.h = w, h
            alvo = max(24, min(80, int(w * h / (11000 * escala * escala))))
            if alvo != len(self.nos):
                for linha, _nivel in self.elos.values():
                    self.tela.itemconfigure(linha, state="hidden")
                    self.livres.append(linha)
                self.elos = {}
            while len(self.nos) > alvo:
                self.tela.delete(self.nos.pop()[5])
            while len(self.nos) < alvo:
                desenho = self.tela.create_oval(0, 0, 0, 0, fill=self.cor_no, width=0, tags="rede")
                self.nos.append([random.random() * w, random.random() * h,
                                 (random.random() - 0.5) * 60 * escala, (random.random() - 0.5) * 60 * escala,
                                 max(1, int(round(random.choice((1, 1, 2, 2, 3)) * escala))), desenho])
            for no in self.nos:  # a janela encolheu: ninguém fica de fora
                no[0], no[1] = min(no[0], w), min(no[1], h)

        def apagar_mouse(self):
            self.tela.itemconfigure(self.ponto, state="hidden")
            for fio in self.fios[:self.fios_usados]:
                self.tela.itemconfigure(fio, state="hidden")
            self.fios_usados, self.com_mouse = 0, False

        def passo(self):
            # perf_counter: o time.monotonic anda de 15 em 15 ms no Windows, pouco para medir um quadro
            inicio = time.perf_counter()
            try:
                espera = self.mover()
            except tk.TclError:
                return  # a janela fechou
            except Exception:
                espera = 200  # um quadro com defeito não pode parar a animação
            gasto = int((time.perf_counter() - inicio) * 1000)
            raiz.after(max(5, espera - gasto), self.passo)

        def mover(self):
            """Um quadro da animação. Devolve em quantos milissegundos deve vir o próximo."""
            tela, nos = self.tela, self.nos
            agora = time.perf_counter()
            dt = min(0.1, agora - self.antes)
            self.antes = agora
            if raiz.state() != "normal":
                if self.com_mouse:  # para o mouse não reaparecer desenhado, parado, quando a janela voltar
                    self.apagar_mouse()
                return 400  # minimizada: não gasta processador
            w, h = self.w, self.h
            ponteiro = raiz.winfo_pointerxy()
            if ponteiro != self.ponteiro:
                self.ponteiro, self.mexeu = ponteiro, agora
            mx, my = ponteiro[0] - tela.winfo_rootx(), ponteiro[1] - tela.winfo_rooty()
            try:
                foco = raiz.focus_displayof() is not None
                # o mouse só conta em cima desta janela (e não de outra, na frente). Com outro
                # programa em uso, só enquanto se mexe: esquecido ali, não segura a animação
                mouse = (0 <= mx < w and 0 <= my < tela.winfo_height() and (foco or agora - self.mexeu < 5)
                         and raiz.winfo_containing(*ponteiro) is not None)
                em_uso = mouse or foco
            except KeyError:
                mouse, em_uso = False, True
            if not em_uso and not self.com_mouse:
                return 250  # outro programa em uso: a rede espera parada, sem gastar processador
            my += int(tela.canvasy(0))  # com a janela rolada, a posição no desenho é mais abaixo

            empurrao = REDE_EMPURRAO * escala
            for no in nos:
                x, y = no[0] + no[2] * dt, no[1] + no[3] * dt
                if x < 0 or x > w:
                    no[2] = -no[2]
                    x = min(max(x, 0), w)
                if y < 0 or y > h:
                    no[3] = -no[3]
                    y = min(max(y, 0), h)
                if mouse:
                    dx, dy = mx - x, my - y
                    d = (dx * dx + dy * dy) ** 0.5
                    if d < empurrao:
                        f = (empurrao - d) / empurrao * 1.2 * dt
                        x -= dx * f
                        y -= dy * f
                no[0], no[1] = x, y
                r, cx, cy = no[4], int(x + 0.5), int(y + 0.5)  # em pixels inteiros: o ponto não treme
                tela.coords(no[5], cx - r, cy - r, cx + r, cy + r)

            # linhas entre nós próximos (as muito fracas nem são desenhadas)
            alcance = REDE_ALCANCE * escala
            corte = (alcance * 0.9) ** 2
            atuais = {}
            total = len(nos)
            for i in range(total):
                xi, yi = nos[i][0], nos[i][1]
                for j in range(i + 1, total):
                    dx = xi - nos[j][0]
                    if -alcance < dx < alcance:
                        dy = yi - nos[j][1]
                        d2 = dx * dx + dy * dy
                        if d2 < corte:
                            atuais[(i, j)] = min(REDE_NIVEIS, int((1 - d2 ** 0.5 / alcance) * REDE_NIVEIS) + 1)
            elos, livres = self.elos, self.livres
            for chave in [c for c in elos if c not in atuais]:
                linha = elos.pop(chave)[0]
                tela.itemconfigure(linha, state="hidden")
                livres.append(linha)
            for chave, nivel in atuais.items():
                elo = elos.get(chave)
                if elo is None:
                    if not livres:
                        continue
                    elo = elos[chave] = [livres.pop(), 0]
                    tela.itemconfigure(elo[0], state="normal")
                a, b = nos[chave[0]], nos[chave[1]]
                tela.coords(elo[0], a[0], a[1], b[0], b[1])
                if elo[1] != nivel:
                    elo[1] = nivel
                    tela.itemconfigure(elo[0], fill=self.cor_elo[nivel])

            # o mouse: um ponto lilás e linhas até os nós em volta
            usados = 0
            if mouse:
                r = 5 * escala
                tela.coords(self.ponto, mx - r, my - r, mx + r, my + r)
                tela.itemconfigure(self.ponto, state="normal")
                alcance = REDE_ALCANCE_MOUSE * escala
                for no in nos:
                    dx, dy = mx - no[0], my - no[1]
                    d = (dx * dx + dy * dy) ** 0.5
                    if d < alcance and usados < len(self.fios):
                        nivel = min(REDE_NIVEIS, int((1 - d / alcance) * REDE_NIVEIS) + 1)
                        fio = self.fios[usados]
                        usados += 1
                        tela.coords(fio, mx, my, no[0], no[1])
                        tela.itemconfigure(fio, state="normal", fill=self.cor_fio[nivel],
                                           width=2 if nivel > REDE_NIVEIS // 2 else 1)
            else:
                tela.itemconfigure(self.ponto, state="hidden")
            for fio in self.fios[usados:self.fios_usados]:
                tela.itemconfigure(fio, state="hidden")
            self.fios_usados = usados
            self.com_mouse = mouse  # só no fim: um quadro interrompido antes disto é refeito
            return 30

    class Painel:
        def __init__(self):
            self.cfg = carregar_config()
            usar_tema(self.cfg["tema"])
            self.chrome = achar_chrome()
            self.ffmpeg = achar_ffmpeg()
            self.fila = queue.Queue()
            self.convertendo = {}   # id -> porcentagem
            self.erros = {}         # id -> mensagem
            self.linhas = {}        # id -> elementos da linha da conta
            self.campos = {}        # "link" ou id da conta -> campo de texto
            self.icones = {}        # id -> ((cor, número), ícone grande, ícone pequeno)
            self.avatares = {}      # (cor, número) -> imagem do ícone da conta no painel
            self.minis = {}         # id -> (chave, miniatura, prévia grande)
            self.gerando = set()    # ids com a miniatura sendo gerada
            self.previa = None      # janelinha da prévia, quando o mouse está na miniatura
            self.pids = {}          # pid de um Chrome -> id da conta (ou None)
            self.janelas = {}       # id -> janelas abertas da conta
            self.abertas = set()    # ids das contas com janela aberta
            self.abrindo = {}       # id -> prazo para a janela recém-aberta aparecer
            self.total = self.visivel = 0  # altura do conteúdo e da parte dele que aparece na janela
            self.resto = 0.0        # fração de pixel que sobrou da roda do mouse
            self.pega = None        # arrastando a barrinha: distância do mouse até o topo dela

            raiz.title(NOME)
            raiz.configure(bg=FUNDO)
            raiz.resizable(False, False)
            self.logo = None
            if os.path.isfile(ICONE):
                try:
                    raiz.iconbitmap(ICONE)
                    self.logo = ImageTk.PhotoImage(
                        Image.open(ICONE).convert("RGBA").resize((px(44), px(44)), Image.LANCZOS))
                except (tk.TclError, OSError, ValueError):
                    pass

            # A janela inteira é uma tela de desenho: o fundo e a rede ficam embaixo, e os
            # textos, botões e campos são postos por cima, cada um no seu lugar.
            self.tela = tk.Canvas(raiz, width=px(LARGURA), height=px(400), bg=FUNDO, bd=0,
                                  highlightthickness=0, yscrollincrement=1)
            self.tela.pack()
            self.rede = Rede(self.tela)
            # Conteúdo mais alto que a tela rola: com a roda do mouse, com Page Up e Page Down ou
            # pela barrinha da margem direita, que só aparece nesse caso.
            self.rolo = self.tela.create_line(0, 0, 0, 0, width=px(5), capstyle="round", state="hidden",
                                              tags="rolo")
            self.tela.bind("<Button-1>", self.pegar_rolo)
            self.tela.bind("<B1-Motion>", self.arrastar_rolo)
            raiz.bind_all("<MouseWheel>", self.rodar)
            raiz.bind_all("<Prior>", lambda _e: self.rolar(self.topo() - self.visivel * 9 // 10))
            raiz.bind_all("<Next>", lambda _e: self.rolar(self.topo() + self.visivel * 9 // 10))
            self.link = tk.StringVar(value=self.cfg["link"])
            self.link.trace_add("write", lambda *_: self.guardar_link())
            self.montar()

            raiz.update_idletasks()
            _x, ay, _w, ah = area_de_trabalho()
            raiz.geometry("+%d+%d" % (
                max(0, (raiz.winfo_screenwidth() - raiz.winfo_reqwidth()) // 2),
                # a um terço da sobra da tela, sem deixar o pé da janela atrás da barra de tarefas
                max(ay, min((raiz.winfo_screenheight() - raiz.winfo_reqheight()) // 3,
                            ay + ah - raiz.winfo_reqheight() - MOLDURA))))
            raiz.attributes("-alpha", 0.0)  # invisível até a barra de título ganhar as cores do tema
            raiz.deiconify()
            raiz.update_idletasks()
            vestir_barra()
            raiz.attributes("-alpha", 1.0)
            raiz.after(50, self.rede.passo)
            raiz.after(100, self.ler_fila)
            raiz.after(300, self.vigiar)

        def trocar_tema(self, nome):
            if nome == self.cfg["tema"]:
                return
            self.cfg["tema"] = nome
            usar_tema(nome)
            raiz.configure(bg=FUNDO)
            self.tela.configure(bg=FUNDO)
            self.rede.pintar()
            self.montar()
            vestir_barra()
            try:
                self.salvar()
            except OSError:
                pass  # o tema já vale nesta janela; o próximo salvamento grava a escolha

        def montar(self):
            """Desenha a janela inteira (de novo, sempre que a lista de contas ou o tema muda)."""
            self.esconder_previa()
            tela = self.tela
            foco = None  # campo que está com o cursor (o link ou o nome de uma conta) e a posição dele
            try:
                atual = raiz.focus_lastfor()
            except KeyError:
                atual = None
            for chave, w in self.campos.items():
                if w is atual:
                    foco = (chave, w.index("insert"))
            tela.delete("ui")
            for filho in tela.winfo_children():
                filho.destroy()
            self.linhas, self.campos = {}, {}

            largura = px(LARGURA)
            x0, x1 = px(24), largura - px(24)        # laterais dos cartões
            xi, xf = x0 + px(23), x1 - px(23)        # laterais do conteúdo dos cartões
            a_titulo = medir["titulo"].metrics("linespace")
            a_pequena = medir["pequena"].metrics("linespace")
            cartoes = []

            def por(widget, x, y, ancora, **mais):
                tela.create_window(x, y, window=widget, anchor=ancora, tags="ui", **mais)

            def escrever(x, y, texto, fonte=F_PEQUENA, cor=SUAVE, ancora="nw", **mais):
                return tela.create_text(x, y, text=texto, font=fonte, fill=cor, anchor=ancora,
                                        tags=("ui", "frente"), **mais)

            def titulo(y, numero, texto, descricao):
                """Número, título e descrição de um cartão. Devolve a altura que ocupou."""
                altura = a_titulo + px(4) + a_pequena
                lado = px(26)
                por(tk.Label(tela, image=forma(lado, lado, lado // 2, INFO_BG), text=str(numero),
                             compound="center", fg=REALCE, bg=CARTAO, bd=0, font=F_PILULA),
                    xi, y + altura // 2, "w")
                escrever(xi + lado + px(14), y, texto, F_TITULO, TEXTO_FORTE)
                escrever(xi + lado + px(14), y + a_titulo + px(4), descricao)
                return altura

            # ---- topo: logo e nome à esquerda; resumo e escolha do tema à direita
            topo = px(92)
            x = px(27)
            if self.logo:
                tela.create_image(x, topo // 2, image=self.logo, anchor="w", tags=("ui", "frente"))
                x += px(44) + px(16)
            a_topo = medir["topo"].metrics("linespace")
            y = (topo - a_topo - a_pequena) // 2
            escrever(x, y, NOME, F_TOPO, TEXTO_FORTE)
            escrever(x, y + a_topo, "Vídeos em loop como câmera no Google Meet")
            # a escolha do tema fica numa plaquinha (desenhada no fundo, como os cartões)
            x = x1 - px(5)
            for nome, rotulo in (("escuro", "☾  Escuro"), ("claro", "☀  Claro")):  # da direita para a esquerda
                b = Botao(tela, rotulo, lambda n=nome: self.trocar_tema(n), altura=30, margem=12,
                          tipo="seg_on" if nome == self.cfg["tema"] else "seg_off", fonte=F_PILULA)
                por(b, x, topo // 2, "e")
                x -= b.winfo_reqwidth() + px(4)
            x -= px(1)
            cartoes.append((x, topo // 2 - px(20), x1, topo // 2 + px(20)))
            # o resumo é desenhado na própria tela: o fundo aparece em volta dele
            self.resumo = (tela.create_image(x - px(14), topo // 2, anchor="e", tags=("ui", "frente")),
                           escrever(x - px(25), topo // 2, "", F_PILULA, ancora="e"))
            y = topo + px(4)

            problema = None
            if not self.chrome:
                problema = "O Google Chrome não foi encontrado neste computador."
            elif not self.ffmpeg:
                problema = "O conversor (ffmpeg) não foi encontrado: não é possível converter vídeos novos."
            if problema:
                faixa = tk.Label(tela, text=problema, font=F_FORTE, fg=VERMELHO, bg=VERMELHO_BG, anchor="w",
                                 padx=px(16), pady=px(10), highlightthickness=px(1),
                                 highlightbackground=_mistura(CARTAO, VERMELHO, 0.45))
                por(faixa, x0, y, "nw", width=x1 - x0)
                y += faixa.winfo_reqheight() + px(14)

            # ---- 1. reunião
            inicio = y
            y += px(19)
            y += titulo(y, 1, "Reunião", "Cole o link ou o código do Meet. Vazio abre a página inicial do Meet.")
            y += px(14)
            caixa, self.campos["link"], altura = campo(tela, self.link)
            por(caixa, xi, y, "nw", width=xf - xi, height=altura)
            y += altura + px(20)
            cartoes.append((x0, inicio, x1, y))
            y += px(14)

            # ---- 2. contas
            inicio = y
            y += px(19)
            altura = titulo(y, 2, "Contas com vídeo em loop",
                            "Cada conta abre em um Chrome com a cor e o número dela. "
                            "Clique no ícone para trocar a cor.")
            self.seg = {}
            x = xf
            for q in reversed(list(QUALIDADES)):
                b = Botao(tela, q, lambda q=q: self.trocar_qualidade(q), altura=30, margem=12,
                          tipo="seg_on" if q == self.cfg["qualidade"] else "seg_off", fonte=F_PILULA)
                por(b, x, y + altura // 2, "e")
                x -= b.winfo_reqwidth() + px(4)
                self.seg[q] = b
            escrever(x - px(6), y + altura // 2, "Qualidade", ancora="e")
            y += altura + px(12)

            if not self.cfg["contas"]:
                escrever(xi, y + px(12), "Nenhuma conta ainda. Clique em \"Adicionar conta\" para começar.",
                         F_TEXTO)
                y += medir["texto"].metrics("linespace") + px(24)
            alt_linha = px(72)
            for n, conta in enumerate(self.cfg["contas"]):
                cid = conta["id"]
                if n:
                    tela.create_line(xi, y, xf, y, fill=BORDA, tags=("ui", "baixo"))
                    y += px(1)
                meio = y + alt_linha // 2
                x = xi
                icone = tk.Label(tela, image=self.avatar(conta["cor"], n + 1), bg=CARTAO, bd=0, cursor="hand2")
                por(icone, x, meio, "w")
                icone.bind("<ButtonRelease-1>", lambda _e, c=cid: self.trocar_cor(c))
                x += px(40) + px(14)
                mini = tk.Label(tela, bg=CARTAO, bd=0, compound="center", font=F_PEQUENA, fg=SUAVE)
                por(mini, x, meio, "w")
                mini.bind("<Enter>", lambda _e, c=cid, m=mini: self.mostrar_previa(c, m))
                mini.bind("<Leave>", lambda _e: self.esconder_previa())
                x += MINI[0] + px(16)

                # da direita para a esquerda: remover, ação, trocar vídeo, etiqueta
                xd = xf
                remover = Botao(tela, "✕", lambda c=cid: self.remover(c), tipo="perigo", largura=34)
                por(remover, xd, meio, "e")
                xd -= remover.winfo_reqwidth() + px(8)
                acao = Botao(tela, "Abrir no Meet", lambda c=cid: self.acao(c), tipo="primario", largura=132)
                por(acao, xd, meio, "e")
                xd -= acao.winfo_reqwidth() + px(8)
                escolher = Botao(tela, "Trocar vídeo", lambda c=cid: self.escolher(c), largura=124)
                por(escolher, xd, meio, "e")
                xd -= escolher.winfo_reqwidth() + px(14)
                pilula = tk.Label(tela, bg=CARTAO, bd=0, compound="center", font=F_PILULA)
                por(pilula, xd, meio, "e")

                # nome (editável), arquivo e, durante a conversão, a barra de progresso
                nome = tk.StringVar(value=conta["nome"])
                nome.trace_add("write", lambda *_a, c=cid, v=nome: self.renomear(c, v.get()))
                entrada = tk.Entry(tela, textvariable=nome, relief="flat", bd=0, font=F_FORTE, fg=TEXTO_FORTE,
                                   bg=CARTAO, insertbackground=REALCE, width=22, highlightthickness=px(1),
                                   highlightbackground=CARTAO, highlightcolor=REALCE,
                                   selectbackground=SELECAO, selectforeground=TEXTO_FORTE)
                self.campos[cid] = entrada
                a_nome = entrada.winfo_reqheight()
                cima = meio - (a_nome + px(2) + a_pequena) // 2
                por(entrada, x - px(1), cima, "nw")
                arquivo = escrever(x + px(2), cima + a_nome + px(2), "")
                barra = (x + px(2), cima + a_nome + px(6) + a_pequena, px(240), px(4))
                trilho = tela.create_rectangle(barra[0], barra[1], barra[0] + barra[2], barra[1] + barra[3],
                                               fill=BORDA, width=0, state="hidden", tags=("ui", "frente"))
                cheio = tela.create_rectangle(barra[0], barra[1], barra[0], barra[1] + barra[3],
                                              fill=REALCE, width=0, state="hidden", tags=("ui", "frente"))
                self.linhas[cid] = dict(arquivo=arquivo, x_arquivo=x + px(2), pilula=pilula, x_pilula=xd,
                                        trilho=trilho, cheio=cheio, barra=barra, escolher=escolher,
                                        acao=acao, remover=remover, mini=mini, icone=icone)
                self.atualizar(cid)
                self.pintar_miniatura(cid)
                y += alt_linha

            y += px(4)
            tela.create_line(xi, y, xf, y, fill=BORDA, tags=("ui", "baixo"))
            y += px(1) + px(14)
            meio = y + px(20)
            por(Botao(tela, "+  Adicionar conta", self.adicionar, altura=38), xi, meio, "w")
            x = xf
            self.botao_todas = Botao(tela, "Abrir todas as contas", self.abrir_todas, tipo="primario",
                                     altura=38, margem=22)
            por(self.botao_todas, x, meio, "e")
            x -= self.botao_todas.winfo_reqwidth() + px(8)
            self.botao_fechar = Botao(tela, "Fechar todas", self.fechar_todas, altura=38)
            por(self.botao_fechar, x, meio, "e")
            x -= self.botao_fechar.winfo_reqwidth() + px(8)
            self.botao_organizar = Botao(tela, "Organizar janelas", self.organizar, altura=38)
            por(self.botao_organizar, x, meio, "e")
            y += px(40) + px(19)
            cartoes.append((x0, inicio, x1, y))
            y += px(14)

            # ---- 3. você
            inicio = y
            y += px(19)
            altura = titulo(y, 3, "Você (câmera do OBS)", "Antes, clique em \"Iniciar câmera virtual\" no OBS.")
            por(Botao(tela, "Abrir o Meet com a minha câmera", self.minha_camera), xf, y + altura // 2, "e")
            y += altura + px(19)
            cartoes.append((x0, inicio, x1, y))
            y += px(16)

            dica = escrever(x0 + px(2), y, "Na primeira vez, faça login em cada janela. A câmera e o microfone "
                            "já ficam liberados para o Meet, e as janelas abrem lado a lado.",
                            width=x1 - x0 - px(4))
            y = tela.bbox(dica)[3] + px(16)

            # a janela vai, no máximo, até a altura da tela: o que não couber rola
            visivel = self.cabe(y)
            cresceu = visivel > self.visivel
            self.total, self.visivel = y, visivel
            tela.config(height=visivel, scrollregion=(0, 0, largura, y))
            # o fundo (com os cartões) vai por baixo de tudo; a rede passa por cima dele e por
            # baixo dos textos
            self.fundo = ImageTk.PhotoImage(desenhar_fundo(largura, y, cartoes, escala))
            tela.create_image(0, 0, image=self.fundo, anchor="nw", tags=("ui", "fundo"))
            self.rede.ajustar(largura, y)
            tela.tag_lower("fundo")
            tela.tag_raise("rede")
            tela.tag_raise("frente")
            tela.itemconfigure(self.rolo, fill=APAGADO)
            tela.tag_raise("rolo")
            self.rolar(self.topo())
            self.atualizar_resumo()
            alvo = self.campos.get(foco[0]) if foco else None
            if alvo is not None:  # o cursor continua no campo em que estava
                alvo.focus_set()
                alvo.icursor(foco[1])
            if cresceu and raiz.state() == "normal":
                # a janela cresce para baixo: se o pé dela passou da tela, ela sobe o que faltar
                _x, ay, _w, ah = self.area()
                passa = raiz.winfo_rooty() + visivel + px(8) - (ay + ah)
                if passa > 0:
                    raiz.geometry("+%d+%d" % (raiz.winfo_x(), max(ay, raiz.winfo_y() - passa)))

        # ---- rolagem (só quando o conteúdo é mais alto que a tela)

        def area(self):
            """Área útil do monitor em que a janela está (do principal, antes de ela aparecer)."""
            if raiz.state() == "normal":
                try:
                    return area_da_janela(int(raiz.wm_frame(), 16))
                except (tk.TclError, ValueError, OSError):
                    pass
            return area_de_trabalho()

        def cabe(self, altura):
            """Altura da janela para um conteúdo com essa altura: a dele, até o limite da tela."""
            return min(altura, max(px(400), self.area()[3] - MOLDURA))

        def topo(self):
            """Quantos pixels do conteúdo estão escondidos acima da janela."""
            return int(self.tela.canvasy(0))

        def barrinha(self):
            """A barrinha de rolagem: (margem, espaço que ela tem para andar, tamanho dela)."""
            margem = px(10)
            trilho = self.visivel - 2 * margem
            tamanho = max(px(36), trilho * self.visivel // self.total)
            return margem, max(1, trilho - tamanho), tamanho

        def rolar(self, topo):
            """Põe a linha `topo` do conteúdo no alto da janela e acerta a barrinha."""
            tela, sobra = self.tela, self.total - self.visivel
            topo = max(0, min(int(topo), sobra))
            if topo != self.topo():
                self.esconder_previa()
                tela.yview_moveto(topo / self.total)
            if sobra <= 0:
                tela.itemconfigure(self.rolo, state="hidden")
                return
            margem, livre, tamanho = self.barrinha()
            x, y = px(LARGURA) - px(9), topo + margem + livre * topo // sobra
            tela.coords(self.rolo, x, y, x, y + tamanho)
            tela.itemconfigure(self.rolo, state="normal")

        def rodar(self, evento):
            """Roda do mouse, ou dois dedos no touchpad (que manda muitos passos pequenos)."""
            if self.total > self.visivel:
                self.resto -= evento.delta * px(96) / 120
                passo = int(self.resto)
                self.resto -= passo
                if passo:
                    self.rolar(self.topo() + passo)

        def pegar_rolo(self, evento):
            """Clique na margem direita: pega a barrinha, ou a traz para o ponto do clique."""
            self.pega = None
            if self.total > self.visivel and evento.x >= px(LARGURA) - px(20):
                margem, livre, tamanho = self.barrinha()
                y = margem + livre * self.topo() // (self.total - self.visivel)  # o topo dela, na janela
                self.pega = evento.y - y if y <= evento.y <= y + tamanho else tamanho // 2
                self.arrastar_rolo(evento)

        def arrastar_rolo(self, evento):
            if self.pega is not None and self.total > self.visivel:
                margem, livre, _tamanho = self.barrinha()
                self.rolar((evento.y - self.pega - margem) * (self.total - self.visivel) / livre)

        # ---- janelas do Chrome: ícone na barra de tarefas, contas abertas, posição

        def icone(self, cid, numero):
            """Ícone da conta para a barra de tarefas, refeito quando a cor ou o número mudam."""
            chave = (self.conta(cid)["cor"], numero)
            if self.icones.get(cid, (None,))[0] != chave:
                caminho = os.path.join(ICONES, "conta%d.ico" % cid)
                fazer_icone(caminho, *chave)
                self.icones[cid] = (chave,) + carregar_icone(caminho)
            return self.icones[cid][1:]

        def vigiar(self):
            try:
                numero = {c["id"]: n + 1 for n, c in enumerate(self.cfg["contas"])}
                janelas = janelas_chrome()
                vivos = {pid for _j, pid in janelas}
                self.pids = {pid: cid for pid, cid in self.pids.items() if pid in vivos}
                por_conta = {}
                for janela, pid in janelas:
                    if pid not in self.pids:
                        self.pids[pid] = conta_do_processo(pid, self.cfg["contas"])
                    cid = self.pids[pid]
                    if cid in numero:
                        por_conta.setdefault(cid, []).append(janela)
                        aplicar_icone(janela, *self.icone(cid, numero[cid]))
                self.janelas = por_conta
                abertas = set(por_conta)

                agora = time.monotonic()
                chegaram = [cid for cid in self.abrindo if cid in abertas]
                vencidas = [cid for cid, prazo in self.abrindo.items()
                            if prazo < agora and cid not in abertas]
                for cid in chegaram + vencidas:
                    del self.abrindo[cid]
                if chegaram:  # janelas que este painel acabou de abrir vão para o lugar delas
                    self.organizar(chegaram, trazer=False)
                if abertas != self.abertas or chegaram or vencidas:
                    self.abertas = abertas
                    self.atualizar_todas()
                # a tela mudou (outro monitor, outra resolução): a altura da janela acompanha
                if raiz.state() == "normal" and self.cabe(self.total) != self.visivel:
                    self.montar()
            except Exception:
                pass  # a vigilância nunca pode derrubar o painel
            raiz.after(500 if self.abrindo else 1500, self.vigiar)

        def lugar(self, cid):
            """Retângulo da tela reservado para a janela da conta."""
            ordem = [c["id"] for c in self.cfg["contas"]]
            return posicoes(len(ordem), area_de_trabalho(), escala)[ordem.index(cid)]

        def organizar(self, contas=None, trazer=True):
            """Põe as janelas abertas lado a lado (todas, ou só as das contas indicadas)."""
            for cid in (list(self.janelas) if contas is None else contas):
                if cid in self.janelas and any(c["id"] == cid for c in self.cfg["contas"]):
                    for janela in self.janelas[cid]:
                        mover_janela(janela, *self.lugar(cid), trazer=trazer)

        def fechar(self, cid):
            for janela in self.janelas.get(cid, []):
                fechar_janela(janela)

        def fechar_todas(self):
            if self.abertas and messagebox.askyesno(
                    "Fechar todas",
                    "Fechar as janelas de %d conta(s)?\n\nElas saem da reunião." % len(self.abertas)):
                for cid in list(self.janelas):
                    self.fechar(cid)

        # ---- dados

        def conta(self, cid):
            return next(c for c in self.cfg["contas"] if c["id"] == cid)

        def salvar(self):
            salvar_config(self.cfg)

        def guardar_link(self):
            self.cfg["link"] = self.link.get().strip()
            self.salvar()

        def trocar_qualidade(self, q):
            self.cfg["qualidade"] = q
            self.salvar()
            for nome, botao in self.seg.items():
                botao.definir(tipo="seg_on" if nome == q else "seg_off")
            self.atualizar_todas()

        # ---- imagens de cada conta

        def avatar(self, cor, numero):
            """O mesmo ícone que a conta ganha na barra de tarefas, no tamanho da linha."""
            chave = (cor, numero)
            if chave not in self.avatares:
                lado = px(40)
                self.avatares[chave] = ImageTk.PhotoImage(
                    desenhar_icone_conta(cor, numero).resize((lado, lado), Image.LANCZOS))
            return self.avatares[chave]

        def miniatura(self, cid):
            """Miniatura pronta da conta, ou None (e manda gerar, se der)."""
            conta = self.conta(cid)
            origem, chave = origem_miniatura(conta)
            destino = arquivo_miniatura(conta)
            if chave and conta.get("miniatura") == chave and os.path.isfile(destino):
                if self.minis.get(cid, (None,))[0] != chave:
                    try:
                        with Image.open(destino) as arquivo:
                            foto = arquivo.convert("RGB")
                        self.minis[cid] = (chave, arredondada(foto, *MINI, px(8)),
                                           ImageTk.PhotoImage(foto.resize(PREVIA, Image.LANCZOS)))
                    except (OSError, ValueError):
                        return None
                return self.minis[cid][1]
            self.minis.pop(cid, None)
            if chave and self.ffmpeg and cid not in self.gerando:
                self.gerando.add(cid)

                def trabalho():
                    feito = gerar_miniatura(self.ffmpeg, origem, destino)
                    self.fila.put(("miniatura", cid, chave if feito else None))

                threading.Thread(target=trabalho, daemon=True).start()
            return None

        def pintar_miniatura(self, cid):
            if cid not in self.linhas:
                return
            imagem = self.miniatura(cid)
            rotulo = self.linhas[cid]["mini"]
            if imagem:
                rotulo.config(image=imagem, text="", cursor="hand2")
            else:
                rotulo.config(image=forma(*MINI, px(8), NEUTRO_BG, BORDA), cursor="arrow",
                              text="…" if cid in self.gerando else "sem vídeo")

        def mostrar_previa(self, cid, rotulo):
            self.esconder_previa()
            if cid not in self.minis:
                return
            janela = tk.Toplevel(raiz)
            janela.overrideredirect(True)
            janela.attributes("-topmost", True)
            janela.configure(bg=BORDA_FORTE)
            tk.Label(janela, image=self.minis[cid][2], bd=0).pack(padx=px(1), pady=px(1))
            x = rotulo.winfo_rootx() + rotulo.winfo_width() + px(12)
            y = rotulo.winfo_rooty() + rotulo.winfo_height() // 2 - PREVIA[1] // 2
            y = max(px(8), min(y, raiz.winfo_screenheight() - PREVIA[1] - px(64)))
            janela.geometry("+%d+%d" % (x, y))
            self.previa = janela

        def esconder_previa(self):
            if self.previa is not None:
                self.previa.destroy()
                self.previa = None

        # ---- lista

        def atualizar_todas(self):
            for cid in self.linhas:
                self.atualizar(cid)
            self.atualizar_resumo()

        def para_abrir(self):
            """Contas prontas que ainda não estão abertas nem abrindo."""
            return [c["id"] for c in self.cfg["contas"]
                    if c["id"] not in self.convertendo and c["id"] not in self.abertas
                    and c["id"] not in self.abrindo and estado(c, self.cfg["qualidade"]) == "pronto"]

        def atualizar_resumo(self):
            total = len(self.cfg["contas"])
            prontas = sum(1 for c in self.cfg["contas"]
                          if c["id"] not in self.convertendo
                          and estado(c, self.cfg["qualidade"]) == "pronto")
            if not total:
                texto, cor = "Nenhuma conta", SUAVE
            elif self.abertas:
                texto, cor = "%d de %d abertas" % (len(self.abertas), total), REALCE
            elif prontas == total:
                texto, cor = "%d de %d prontas" % (prontas, total), VERDE
            else:
                texto, cor = "%d de %d prontas" % (prontas, total), AMBAR
            fundo = _mistura(FUNDO, cor, 0.16)
            texto = "●  " + texto
            h = px(24)
            self.tela.itemconfigure(self.resumo[0], image=forma(
                medir["pilula"].measure(texto) + px(22), h, h // 2, fundo))
            self.tela.itemconfigure(self.resumo[1], text=texto, fill=cor)
            self.botao_todas.definir(ativo=bool(self.para_abrir() and self.chrome))
            self.botao_fechar.definir(ativo=bool(self.abertas))
            self.botao_organizar.definir(ativo=bool(self.abertas))

        def atualizar(self, cid):
            if cid not in self.linhas:
                return
            w, tela = self.linhas[cid], self.tela
            conta = self.conta(cid)
            video = conta.get("video")
            w["escolher"].definir(texto="Trocar vídeo" if video else "Escolher vídeo")
            convertendo = cid in self.convertendo
            for parte in ("trilho", "cheio"):
                tela.itemconfigure(w[parte], state="normal" if convertendo else "hidden")
            if convertendo:
                p = self.convertendo[cid]
                texto, cor = os.path.basename(video), SUAVE
                pintar_pilula(w["pilula"], "Convertendo %d%%" % p, REALCE, INFO_BG)
                bx, by, largura, altura = w["barra"]
                tela.coords(w["cheio"], bx, by, bx + max(px(2), largura * p // 100), by + altura)
                w["escolher"].definir(ativo=False)
                w["remover"].definir(ativo=False)
                w["acao"].definir(texto="Aguarde…", ativo=False, tipo="primario")
            else:
                w["escolher"].definir(ativo=True)
                w["remover"].definir(ativo=True)
                est = estado(conta, self.cfg["qualidade"])
                aberta, abrindo = cid in self.abertas, cid in self.abrindo
                if cid in self.erros:
                    texto, cor = self.erros[cid], VERMELHO
                    pintar_pilula(w["pilula"], "Erro", VERMELHO, VERMELHO_BG)
                else:
                    texto, cor = (os.path.basename(video) if video else "Nenhum vídeo escolhido"), SUAVE
                    if aberta:
                        pintar_pilula(w["pilula"], "Aberta", REALCE, INFO_BG)
                    elif abrindo:
                        pintar_pilula(w["pilula"], "Abrindo", REALCE, INFO_BG)
                    else:
                        pintar_pilula(w["pilula"], *PILULAS[est])
                if aberta:
                    w["acao"].definir(texto="Fechar", ativo=True, tipo="secundario")
                elif abrindo:
                    w["acao"].definir(texto="Abrindo…", ativo=False, tipo="primario")
                elif est == "converter":
                    w["acao"].definir(texto="Converter", ativo=bool(self.ffmpeg), tipo="primario")
                else:
                    w["acao"].definir(texto="Abrir no Meet", tipo="primario",
                                      ativo=est == "pronto" and bool(self.chrome))
            # o texto ocupa só o espaço livre até a etiqueta de estado
            livre = w["x_pilula"] - w["pilula"].winfo_reqwidth() - px(14) - w["x_arquivo"]
            tela.itemconfigure(w["arquivo"], text=caber(" ".join(texto.split()), medir["pequena"], livre),
                               fill=cor)

        # ---- ações

        def adicionar(self):
            cid = max([c["id"] for c in self.cfg["contas"]], default=0) + 1
            self.cfg["contas"].append({"id": cid, "nome": "Conta %d" % cid, "video": "",
                                       "cor": cor_livre(self.cfg["contas"])})
            self.salvar()
            antes = self.total
            self.montar()
            # com a janela rolada, a lista cresce para cima: o botão continua debaixo do mouse
            self.rolar(self.topo() + self.total - antes)

        def trocar_cor(self, cid):
            """Passa para a próxima cor da paleta."""
            conta = self.conta(cid)
            conta["cor"] = PALETA[(PALETA.index(conta["cor"]) + 1) % len(PALETA)]
            self.salvar()
            # só o ícone muda na janela (o da barra de tarefas é refeito pela vigilância)
            numero = self.cfg["contas"].index(conta) + 1
            self.linhas[cid]["icone"].config(image=self.avatar(conta["cor"], numero))

        def renomear(self, cid, nome):
            self.conta(cid)["nome"] = nome
            self.salvar()

        def remover(self, cid):
            conta = self.conta(cid)
            if not messagebox.askyesno(
                    "Remover conta",
                    "Remover \"%s\" do painel?\n\nO vídeo convertido desta conta será apagado. "
                    "O vídeo original e o login salvo no Chrome ficam como estão." % conta["nome"]):
                return
            try:
                if os.path.isfile(arquivo_convertido(conta)):
                    os.remove(arquivo_convertido(conta))
            except OSError:
                messagebox.showwarning(
                    "Remover conta", "Feche a janela do Chrome desta conta e tente de novo.")
                return
            for sobra in (arquivo_miniatura(conta), os.path.join(ICONES, "conta%d.ico" % cid)):
                try:
                    os.remove(sobra)
                except OSError:
                    pass
            self.cfg["contas"].remove(conta)
            self.erros.pop(cid, None)
            self.minis.pop(cid, None)
            self.salvar()
            self.montar()

        def escolher(self, cid):
            caminho = filedialog.askopenfilename(
                title="Escolha o vídeo", initialdir=BASE,
                filetypes=[("Vídeos", "*.mp4 *.mov *.mkv *.avi *.webm *.m4v"), ("Todos", "*.*")])
            if not caminho:
                return
            conta = self.conta(cid)
            conta["video"] = os.path.normpath(caminho)
            conta.pop("assinatura", None)
            self.salvar()
            self.pintar_miniatura(cid)
            self.iniciar_conversao(cid)

        def acao(self, cid):
            if cid in self.abertas:
                self.fechar(cid)
            elif estado(self.conta(cid), self.cfg["qualidade"]) == "converter":
                self.iniciar_conversao(cid)
            elif self.link_valido():
                self.abrir(cid)

        def iniciar_conversao(self, cid):
            if not self.ffmpeg or cid in self.convertendo:
                self.atualizar(cid)
                return
            conta = self.conta(cid)
            origem, qualidade = conta["video"], self.cfg["qualidade"]
            self.erros.pop(cid, None)
            self.convertendo[cid] = 0
            self.atualizar(cid)
            self.atualizar_resumo()

            def trabalho():
                try:
                    marca = assinatura(origem, qualidade)
                    converter(self.ffmpeg, origem, arquivo_convertido(conta), qualidade,
                              lambda p: self.fila.put(("progresso", cid, p)))
                    self.fila.put(("fim", cid, marca))
                except Exception as e:  # mostrado na linha da conta
                    self.fila.put(("erro", cid, str(e)))

            threading.Thread(target=trabalho, daemon=True).start()

        def ler_fila(self):
            try:
                while True:
                    tipo, cid, valor = self.fila.get_nowait()
                    existe = any(c["id"] == cid for c in self.cfg["contas"])
                    if tipo == "miniatura":
                        self.gerando.discard(cid)
                        if existe:
                            if valor:
                                self.conta(cid)["miniatura"] = valor
                                self.salvar()
                                self.pintar_miniatura(cid)
                            elif cid in self.linhas:
                                self.linhas[cid]["mini"].config(text="sem prévia")
                        continue
                    if tipo == "progresso":
                        if cid in self.convertendo:
                            self.convertendo[cid] = valor
                    else:
                        self.convertendo.pop(cid, None)
                        if tipo == "fim" and existe:
                            self.conta(cid)["assinatura"] = valor
                            self.salvar()
                        elif tipo == "erro":
                            self.erros[cid] = valor
                        self.atualizar_resumo()
                    if existe:
                        self.atualizar(cid)
            except queue.Empty:
                pass
            raiz.after(100, self.ler_fila)

        def link_valido(self):
            try:
                normalizar_link(self.link.get())
                return True
            except ValueError as e:
                messagebox.showwarning("Link da reunião", str(e))
                return False

        def abrir(self, cid):
            """Abre a conta já no lugar dela na tela. O link precisa estar validado."""
            x, y, largura, altura = (int(v / escala) for v in self.lugar(cid))
            abrir_conta(self.chrome, self.conta(cid), self.link.get(), (x, y, largura, altura))
            self.abrindo[cid] = time.monotonic() + 20
            self.atualizar(cid)
            self.atualizar_resumo()

        def abrir_todas(self):
            if self.chrome and self.link_valido():
                for cid in self.para_abrir():
                    self.abrir(cid)

        def minha_camera(self):
            if self.chrome and self.link_valido():
                abrir_minha_camera(self.chrome, self.link.get())

    painel = Painel()
    if ao_iniciar:
        raiz.after(600, lambda: ao_iniciar(raiz, painel))
    raiz.mainloop()


if __name__ == "__main__":
    try:
        main()
    except Exception:
        import traceback
        ctypes.windll.user32.MessageBoxW(0, traceback.format_exc()[-1500:], NOME + " - erro", 0x10)

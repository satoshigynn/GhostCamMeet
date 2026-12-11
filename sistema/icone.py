"""Gera ghostcam.ico, o ícone do GhostCamMeet.

Um fantasma branco de gravata que também é o corpo de uma câmera de vídeo
(a "cunha" à direita é a lente), sobre um quadrado arredondado em degradê.
"""
import os
from PIL import Image, ImageChops, ImageDraw, ImageFilter


def hexrgb(h):
    h = h.lstrip("#")
    return tuple(int(h[i:i + 2], 16) for i in (0, 2, 4))


def gradiente(lado, c1, c2):
    """Degradê diagonal: c1 no canto superior esquerdo, c2 no inferior direito."""
    rampa = Image.linear_gradient("L")
    diagonal = ImageChops.add(rampa, rampa.rotate(90), scale=2).resize((lado, lado), Image.BICUBIC)
    return Image.composite(Image.new("RGB", (lado, lado), c2), Image.new("RGB", (lado, lado), c1), diagonal)


def camada(lado, cor, alfa):
    return Image.merge("RGBA", (*Image.new("RGB", (lado, lado), cor).split(), alfa))


def fantasma(d, x0, y0, x1, y1, pes=3, fill=255):
    """Silhueta de fantasma na caixa: topo redondo, laterais retas e base ondulada."""
    w = x1 - x0
    r, rp = w / 2, w / (2 * pes)
    d.pieslice((x0, y0, x1, y0 + w), 180, 360, fill=fill)
    d.rectangle((x0, y0 + r, x1, y1 - rp), fill=fill)
    for i in range(pes):
        cx = x0 + rp * (2 * i + 1)
        d.ellipse((cx - rp, y1 - 2 * rp, cx + rp, y1), fill=fill)


def desenhar(S=1024):
    k = S / 1024

    def P(*v):
        return tuple(round(x * k) for x in v)

    img = Image.new("RGBA", (S, S), (0, 0, 0, 0))
    mascara = Image.new("L", (S, S), 0)
    ImageDraw.Draw(mascara).rounded_rectangle(P(40, 40, 983, 983), round(224 * k), fill=255)
    img.paste(gradiente(S, hexrgb("#7C6BFF"), hexrgb("#2B1F9E")), (0, 0), mascara)

    # brilho suave no canto superior esquerdo
    brilho = Image.new("L", (S, S), 0)
    ImageDraw.Draw(brilho).ellipse(P(-260, -440, 840, 400), fill=95)
    brilho = ImageChops.multiply(brilho.filter(ImageFilter.GaussianBlur(90 * k)), mascara)
    img = Image.alpha_composite(img, camada(S, (255, 255, 255), brilho))

    # fantasma (corpo da câmera) + lente
    forma = Image.new("L", (S, S), 0)
    d = ImageDraw.Draw(forma)
    fantasma(d, *P(196, 232, 636, 792))
    lente = [P(712, 478), P(826, 404), P(826, 660), P(712, 586)]
    d.polygon(lente, fill=255)
    d.line(lente + [lente[0]], fill=255, width=round(52 * k), joint="curve")
    for x, y in lente:
        d.ellipse((x - 26 * k, y - 26 * k, x + 26 * k, y + 26 * k), fill=255)
    sombra = ImageChops.offset(forma.filter(ImageFilter.GaussianBlur(24 * k)), 0, round(22 * k))
    sombra = ImageChops.multiply(sombra.point(lambda v: int(v * 0.55)), mascara)
    img = Image.alpha_composite(img, camada(S, (22, 14, 92), sombra))
    img.paste((255, 255, 255, 255), (0, 0), forma)

    # olhos e gravata
    d = ImageDraw.Draw(img)
    for cx in (340, 492):
        d.ellipse(P(cx - 31, 388, cx + 31, 474), fill=hexrgb("#241A6B"))
        d.ellipse(P(cx - 2, 400, cx + 18, 420), fill=(255, 255, 255))
    d.polygon([P(416, 742), P(370, 690), P(396, 572), P(436, 572), P(462, 690)], fill=hexrgb("#F43F5E"))
    d.polygon([P(386, 524), P(446, 524), P(437, 580), P(395, 580)], fill=hexrgb("#BE123C"))
    return img


if __name__ == "__main__":
    destino = os.path.join(os.path.dirname(os.path.abspath(__file__)), "ghostcam.ico")
    desenhar().save(destino, sizes=[(16, 16), (20, 20), (24, 24), (32, 32), (40, 40), (48, 48),
                                    (64, 64), (128, 128), (256, 256)])
    print(destino)

# -*- coding: utf-8 -*-
"""Foto pequena da pessoa: aceita JPG, PNG ou WEBP, recorta em quadrado e reduz para 160x160 (JPEG, ~10 KB)."""
import io

from PIL import Image, ImageOps, UnidentifiedImageError

LADO = 160
LIMITE_ENVIO = 5 * 1024 * 1024  # bytes que a pessoa pode enviar (a foto guardada fica bem menor)
FORMATOS = {"JPEG", "PNG", "WEBP"}
Image.MAX_IMAGE_PIXELS = 25_000_000  # recusa imagens gigantes (proteção contra arquivo malicioso)


class ErroFoto(Exception):
    """Mensagem já pronta para mostrar à pessoa."""


def reduzir(dados: bytes) -> bytes:
    if not dados:
        raise ErroFoto("Escolha uma foto.")
    if len(dados) > LIMITE_ENVIO:
        raise ErroFoto("A foto é grande demais (máximo de 5 MB). Escolha uma menor.")
    try:
        img = Image.open(io.BytesIO(dados))
        if img.format not in FORMATOS:
            raise ErroFoto("Use uma foto JPG, PNG ou WEBP.")
        img = ImageOps.exif_transpose(img)  # foto de celular vem deitada: endireita
        img = img.convert("RGB")
    except ErroFoto:
        raise
    except (UnidentifiedImageError, OSError, Image.DecompressionBombError, ValueError):
        raise ErroFoto("Não consegui abrir esse arquivo como foto. Use uma foto JPG, PNG ou WEBP.")
    img = ImageOps.fit(img, (LADO, LADO), method=Image.LANCZOS, centering=(0.5, 0.4))  # quadrado, um pouco mais para o rosto
    saida = io.BytesIO()
    img.save(saida, "JPEG", quality=82, optimize=True)  # re-gravar também descarta qualquer metadado (GPS etc.)
    return saida.getvalue()

# -*- coding: utf-8 -*-
"""Leitura de nota fiscal de consumidor (NFC-e) e NF-e, sem IA: chave de acesso, QR code da SEFAZ (MG primeiro), XML e PDF.

Regras:
- Nunca lê nem devolve o CPF/CNPJ do consumidor (grupo <dest> do XML, linhas "CONSUMIDOR" do PDF/HTML): o que sai daqui
  é só estabelecimento, data, total, chave de acesso e itens.
- O servidor só abre endereços https de uma lista fechada de sites oficiais da SEFAZ (SEFAZ_PERMITIDOS), sem seguir
  redirecionamento para fora dela e com limite de tamanho e de tempo: o QR code não pode fazer o servidor abrir outro endereço.
- Tudo o que sai daqui vira RASCUNHO: a pessoa confere item por item antes de gravar.
Funções puras, sem banco (o acesso à rede fica isolado em `baixar_pagina_sefaz`)."""
import io
import re
import xml.etree.ElementTree as ET
from datetime import date, datetime
from decimal import Decimal
from html import unescape
from urllib.parse import urlsplit, parse_qs, quote

from compras_logica import valor_br, q2

MAX_ARQUIVO = 2 * 1024 * 1024
MAX_ITENS = 300
UF_CODIGOS = {"31": "MG"}  # estados com leitura pelo QR code; os demais caem no XML/PDF ou na digitação
# site oficial da SEFAZ de cada estado aceito: host exato -> prefixo do caminho
SEFAZ_PERMITIDOS = {
    "portalsped.fazenda.mg.gov.br": "/portalnfce/",
    "nfce.fazenda.mg.gov.br": "/portalnfce/",
}
_P_QR = re.compile(r"^\d{44}(\|[0-9A-Za-z]{1,128}){1,6}$")


class NotaInvalida(Exception):
    """Mensagem pronta para mostrar à pessoa (sem dado sensível)."""


# ------------------------------------------------------------------ chave de acesso
def digito_chave(chave43):
    soma, peso = 0, 2
    for d in reversed(chave43):
        soma += int(d) * peso
        peso = 2 if peso == 9 else peso + 1
    dv = 11 - (soma % 11)
    return 0 if dv >= 10 else dv


def chave_valida(chave):
    return bool(re.fullmatch(r"\d{44}", chave or "")) and digito_chave(chave[:43]) == int(chave[43])


def info_chave(chave):
    """{'uf': 'MG'|código, 'modelo': '65'|'55', 'aamm': '2612'} de uma chave válida."""
    return {"uf": UF_CODIGOS.get(chave[:2], chave[:2]), "modelo": chave[20:22], "aamm": chave[2:6]}


def achar_chave(texto):
    """A chave de acesso (44 números, com ou sem espaços ou pontos entre os grupos) com dígito verificador certo, ou None.
    Procura linha a linha e depois em duas linhas seguidas (chave quebrada no PDF), sempre exigindo exatamente 44 números
    seguidos: um número colado antes ou depois (hora, CNPJ) descarta o trecho, para não montar uma chave errada por acaso."""
    linhas = str(texto or "").splitlines() or [""]
    candidatos = [re.sub(r"[ \t.]", "", l) for l in linhas]
    candidatos += [candidatos[i] + candidatos[i + 1] for i in range(len(candidatos) - 1)]
    for c in candidatos:
        for m in re.finditer(r"(?<!\d)\d{44}(?!\d)", c):
            if chave_valida(m.group(0)):
                return m.group(0)
    return None


# ------------------------------------------------------------------ QR code / endereço da SEFAZ
def endereco_sefaz(texto):
    """Do conteúdo do QR code (ou do endereço colado), devolve (url_segura, chave) se for um endereço aceito, senão levanta NotaInvalida.
    A url devolvida é REMONTADA a partir das partes conferidas (https, host da lista, caminho do site, só o parâmetro p)."""
    s = str(texto or "").strip()
    if not s.lower().startswith(("http://", "https://")):
        raise NotaInvalida("Isso não é o endereço do QR code da nota.")
    try:
        u = urlsplit(s)
    except ValueError:
        raise NotaInvalida("Endereço do QR code inválido.") from None
    host = (u.hostname or "").lower()
    if host not in SEFAZ_PERMITIDOS:
        raise NotaInvalida("Por enquanto o app lê pelo QR code só notas de MG. Para outro estado, envie o XML ou o PDF da nota.")
    if u.port not in (None, 443) or u.username or u.password:
        raise NotaInvalida("Endereço do QR code inválido.")
    prefixo = SEFAZ_PERMITIDOS[host]
    caminho = u.path or ""
    if not caminho.startswith(prefixo) or not re.fullmatch(r"/[A-Za-z0-9/._-]{1,200}", caminho) or ".." in caminho:
        raise NotaInvalida("Endereço do QR code inválido.")
    p = (parse_qs(u.query).get("p") or [""])[0]
    if not _P_QR.match(p):
        raise NotaInvalida("O QR code não traz a chave da nota.")
    chave = p[:44]
    if not chave_valida(chave):
        raise NotaInvalida("A chave da nota no QR code não confere.")
    return f"https://{host}{caminho}?p={quote(p, safe='|')}", chave


def baixar_pagina_sefaz(url, sessao=None, timeout=(5, 12)):
    """Baixa a página da nota só de um endereço aceito, sem seguir redirecionamento para fora da lista, até MAX_ARQUIVO."""
    import requests
    s = sessao or requests
    atual = url
    for _ in range(4):
        endereco_permitido(atual)
        r = s.get(atual, timeout=timeout, allow_redirects=False, stream=True,
                  headers={"User-Agent": "HUB-J FLUX (leitura de nota fiscal)", "Accept": "text/html"})
        if r.status_code in (301, 302, 303, 307, 308):
            destino = r.headers.get("Location", "")
            if destino.startswith("/"):
                h = urlsplit(atual)
                destino = f"https://{h.hostname}{destino}"
            atual = destino
            continue
        if r.status_code != 200:
            raise NotaInvalida("O site da SEFAZ não respondeu agora. Tente de novo mais tarde ou envie o XML ou o PDF.")
        corpo = b""
        for parte in r.iter_content(65536):
            corpo += parte
            if len(corpo) > MAX_ARQUIVO:
                raise NotaInvalida("A página da nota veio grande demais.")
        enc = r.encoding or "utf-8"
        try:
            return corpo.decode(enc, errors="replace")
        except LookupError:
            return corpo.decode("utf-8", errors="replace")
    raise NotaInvalida("O site da SEFAZ redirecionou demais.")


def endereco_permitido(url):
    """Levanta NotaInvalida se o endereço não for https num host da lista e no caminho do site da SEFAZ."""
    try:
        u = urlsplit(url)
    except ValueError:
        raise NotaInvalida("Endereço inválido.") from None
    host = (u.hostname or "").lower()
    if u.scheme != "https" or host not in SEFAZ_PERMITIDOS or u.port not in (None, 443) or u.username or u.password \
            or not (u.path or "").startswith(SEFAZ_PERMITIDOS[host]):
        raise NotaInvalida("O site da SEFAZ mandou para um endereço que o app não abre.")
    return True


# ------------------------------------------------------------------ itens: utilidades
_UN = {"KG": "kg", "KGS": "kg", "G": "g", "GR": "g", "GRS": "g", "L": "l", "LT": "l", "LTS": "l", "LITRO": "l", "ML": "ml"}


def unidade(u):
    return _UN.get(re.sub(r"[^A-Z]", "", str(u or "").upper()), "un")


def _limpa(t, n):
    t = re.sub(r"\s+", " ", unescape(str(t or ""))).strip()
    t = re.sub(r"\b\d{3}\.?\d{3}\.?\d{3}-?\d{2}\b", "", t)  # nunca deixa passar algo com cara de CPF
    return t[:n].strip()


def _item(descricao, quantidade, un, preco_unitario, total, codigo=None):
    desc = _limpa(descricao, 160)
    qtd = valor_br(quantidade) if not isinstance(quantidade, Decimal) else quantidade
    tot = valor_br(total) if not isinstance(total, Decimal) else total
    pu = valor_br(preco_unitario) if preco_unitario is not None and not isinstance(preco_unitario, Decimal) else preco_unitario
    if not desc or qtd is None or qtd <= 0 or tot is None or tot < 0:
        return None
    if pu is None or pu < 0:
        pu = (tot / qtd)
    cod = re.sub(r"\D", "", str(codigo or ""))[:20] or None
    if cod and len(cod) not in (8, 12, 13, 14):
        cod = None
    return {"descricao": desc, "quantidade": qtd.quantize(Decimal("0.001")), "unidade": unidade(un),
            "preco_unitario": pu.quantize(Decimal("0.0001")), "total": q2(tot), "codigo_barras": cod}


def _data_br(texto):
    m = re.search(r"(\d{2})/(\d{2})/(\d{4})", texto or "")
    if not m:
        return None
    try:
        return date(int(m.group(3)), int(m.group(2)), int(m.group(1)))
    except ValueError:
        return None


def _resultado(estabelecimento, data, total, chave, itens, origem):
    itens = [i for i in itens if i][:MAX_ITENS]
    soma = sum((i["total"] for i in itens), Decimal(0))
    return {"estabelecimento": _limpa(estabelecimento, 120) or "Estabelecimento", "data": data or date.today(),
            "total": q2(total) if total is not None and total >= 0 else q2(soma), "chave": chave, "itens": itens, "origem": origem}


# ------------------------------------------------------------------ XML (NF-e / NFC-e)
def ler_xml(bruto):
    if len(bruto) > MAX_ARQUIVO:
        raise NotaInvalida("Arquivo grande demais (máximo 2 MB).")
    baixo = bruto.lower()
    if b"<!doctype" in baixo or b"<!entity" in baixo:
        raise NotaInvalida("Esse XML não é uma nota fiscal válida.")
    try:
        raiz = ET.fromstring(bruto)
    except ET.ParseError:
        raise NotaInvalida("Esse arquivo não é um XML de nota fiscal.") from None

    def sem_ns(tag):
        return tag.split("}", 1)[-1]

    inf = next((e for e in raiz.iter() if sem_ns(e.tag) == "infNFe"), None)
    if inf is None:
        raise NotaInvalida("Esse XML não é uma nota fiscal (NF-e ou NFC-e).")

    def filho(e, *caminho):
        for nome in caminho:
            if e is None:
                return None
            e = next((c for c in e if sem_ns(c.tag) == nome), None)
        return e

    def texto(e, *caminho):
        x = filho(e, *caminho)
        return (x.text or "").strip() if x is not None and x.text else ""

    chave = re.sub(r"\D", "", inf.get("Id", ""))[:44]
    chave = chave if chave_valida(chave) else None
    est = texto(inf, "emit", "xFant") or texto(inf, "emit", "xNome")
    dh = texto(inf, "ide", "dhEmi") or texto(inf, "ide", "dEmi")
    try:
        data = datetime.fromisoformat(dh[:10]).date() if dh else None
    except ValueError:
        data = None
    total = valor_br(texto(inf, "total", "ICMSTot", "vNF"))
    itens = []
    for det in (c for c in inf if sem_ns(c.tag) == "det"):  # <dest> (consumidor) nunca é lido
        prod = filho(det, "prod")
        if prod is None:
            continue
        cean = texto(prod, "cEAN")
        itens.append(_item(texto(prod, "xProd"), Decimal(texto(prod, "qCom") or "0"), texto(prod, "uCom"),
                           Decimal(texto(prod, "vUnCom") or "0"), Decimal(texto(prod, "vProd") or "0"), cean if cean.isdigit() else None))
    if not any(itens):
        raise NotaInvalida("Não encontrei itens nesse XML.")
    return _resultado(est, data, total, chave, itens, "xml")


# ------------------------------------------------------------------ página da SEFAZ (HTML)
def _sem_tags(h):
    return re.sub(r"\s+", " ", unescape(re.sub(r"<[^>]+>", " ", h))).strip()


def ler_html_sefaz(html, chave=None):
    """Lê a página de consulta da NFC-e. Dois formatos conhecidos:
    (a) o padrão usado por vários estados (spans txtTit/Rqtd/RUN/RvlUnit/valor);
    (b) a tabela do portal de MG (descrição, 'Qtde total de ítens', 'UN:', 'Valor total R$')."""
    h = re.sub(r"(?is)<(script|style)[^>]*>.*?</\1>", " ", html or "")
    itens = []
    # (a)
    for bloco in re.findall(r'(?is)<span[^>]*class="txtTit[^"]*"[^>]*>.*?(?=<span[^>]*class="txtTit|</table>|$)', h):
        desc = re.search(r'(?is)class="txtTit[^"]*"[^>]*>(.*?)</span>', bloco)
        qtd = re.search(r'(?is)class="Rqtd"[^>]*>(.*?)</span>', bloco)
        un = re.search(r'(?is)class="RUN"[^>]*>(.*?)</span>', bloco)
        vu = re.search(r'(?is)class="RvlUnit"[^>]*>(.*?)</span>', bloco)
        vt = re.search(r'(?is)class="valor"[^>]*>(.*?)</span>', bloco)
        if desc and qtd and vt:
            num = lambda m: re.sub(r"[^\d.,]", "", _sem_tags(m.group(1))) if m else None
            itens.append(_item(_sem_tags(desc.group(1)), num(qtd), _sem_tags(un.group(1)).split(":")[-1] if un else "UN",
                               num(vu), num(vt)))
    # (b)
    if not itens:
        for linha in re.findall(r"(?is)<tr[^>]*>(.*?)</tr>", h):
            t = _sem_tags(linha)
            m = re.search(r"^(.*?)\s*(?:\(C[óo]digo:\s*(\d+)\s*\))?\s*Qtde\.? total de [íi]tens:\s*([\d.,]+)\s*UN:\s*([A-Za-z]+)\s*Valor total R\$:?\s*R?\$?\s*([\d.,]+)", t)
            if m:
                itens.append(_item(m.group(1), m.group(3).replace(".", ",") if m.group(3).count(".") == 1 and "," not in m.group(3) else m.group(3),
                                   m.group(4), None, m.group(5), None))
    if not any(itens):
        raise NotaInvalida("Não consegui ler os itens dessa nota no site da SEFAZ. Envie o XML ou o PDF da nota.")
    texto = _sem_tags(h)
    est = ""
    m = re.search(r'(?is)<div[^>]*(?:id="u20"|class="txtTopo")[^>]*>(.*?)</div>', h)
    if m:
        est = _sem_tags(m.group(1))
    if not est:
        m = re.search(r"(?is)<th[^>]*>\s*<h4>\s*<b>(.*?)</b>", h)
        est = _sem_tags(m.group(1)) if m else ""
    total = None
    m = re.search(r"(?i)Valor a pagar R\$:?\s*([\d.,]+)", texto) or re.search(r"(?i)Valor total R\$:?\s*([\d.,]+)\s*$", texto)
    if m:
        total = valor_br(m.group(1))
    data = None
    m = re.search(r"(?i)Emiss[ãa]o:?\s*(\d{2}/\d{2}/\d{4})", texto) or re.search(r"(?i)Data de Emiss[ãa]o\s*(\d{2}/\d{2}/\d{4})", texto)
    data = _data_br(m.group(1)) if m else _data_br(texto)
    return _resultado(est, data, total, chave or achar_chave(texto), itens, "qrcode")


# ------------------------------------------------------------------ PDF (DANFE NFC-e com texto)
_LINHA_PDF = re.compile(
    r"^(?:\d{1,3}\s+)?(?:(\d{8,14})\s+)?(.+?)\s+(\d+(?:[.,]\d{1,4})?)\s+(UN|UND|KG|G|GR|L|LT|ML|PC|PCT|CX|DZ|FD|BD|SC|FR)\s+(?:X\s+)?(\d+[.,]\d{2,4})\s+(\d+[.,]\d{2})$",
    re.I)


def ler_pdf(bruto):
    if len(bruto) > MAX_ARQUIVO:
        raise NotaInvalida("Arquivo grande demais (máximo 2 MB).")
    if not bruto.startswith(b"%PDF"):
        raise NotaInvalida("Esse arquivo não é um PDF.")
    import pdfplumber
    try:
        with pdfplumber.open(io.BytesIO(bruto)) as pdf:
            texto = "\n".join((p.extract_text() or "") for p in pdf.pages[:10])
    except Exception:
        raise NotaInvalida("Não consegui abrir esse PDF.") from None
    if not texto.strip():
        raise NotaInvalida("Esse PDF não tem texto (parece uma foto). Leia o QR code ou envie o XML.")
    linhas = [re.sub(r"\s+", " ", l).strip() for l in texto.splitlines()]
    linhas = [l for l in linhas if l and not re.search(r"(?i)consumidor|cpf|cnpj do consumidor", l)]
    itens = []
    for l in linhas:
        m = _LINHA_PDF.match(l)
        if m:
            itens.append(_item(m.group(2), m.group(3), m.group(4), m.group(5), m.group(6), m.group(1)))
    if not any(itens):
        raise NotaInvalida("Não encontrei os itens nesse PDF. Leia o QR code ou envie o XML.")
    est = next((l for l in linhas if not re.search(r"\d{2}\.\d{3}\.\d{3}/\d{4}-\d{2}|^cnpj|documento auxiliar|danfe", l, re.I)), "")
    total = None
    junto = "\n".join(linhas)
    m = re.search(r"(?im)^valor (?:a pagar|total)\s*R?\$?\s*([\d.,]+)\s*$", junto)
    if m:
        total = valor_br(m.group(1))
    m = re.search(r"(?i)emiss[ãa]o:?\s*(\d{2}/\d{2}/\d{4})", junto)
    data = _data_br(m.group(1)) if m else _data_br(junto)
    return _resultado(est, data, total, achar_chave(junto), itens, "pdf")


def tipo_arquivo(bruto, nome=""):
    cab = bruto[:1024].lstrip()
    if cab.startswith(b"%PDF"):
        return "pdf"
    if cab.startswith(b"<?xml") or cab.startswith(b"<nfeProc") or cab.startswith(b"<NFe") or b"<infNFe" in bruto[:8192]:
        return "xml"
    n = (nome or "").lower()
    return "pdf" if n.endswith(".pdf") else ("xml" if n.endswith(".xml") else None)

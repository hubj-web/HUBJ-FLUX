# -*- coding: utf-8 -*-
"""Compras detalhadas (cupons): regras puras, sem banco. Preço por unidade de medida, leitura de planilha/colagem e comparação.
Nada aqui cria lançamento nem mexe em valor financeiro: o cupom é só o DETALHE de um gasto que já existe."""
import csv
import io
import re
import unicodedata
from decimal import Decimal, InvalidOperation, ROUND_HALF_UP

UNIDADES = ("un", "kg", "g", "l", "ml")
MAX_ITENS = 300
# quanto vale 1 da unidade na unidade-base de comparação (kg, l, un)
_FATOR = {"un": (Decimal(1), "un"), "kg": (Decimal(1), "kg"), "g": (Decimal("0.001"), "kg"), "l": (Decimal(1), "l"), "ml": (Decimal("0.001"), "l")}
_CABECALHOS = {"descricao": "descricao", "descrição": "descricao", "item": "descricao", "produto": "descricao", "quantidade": "quantidade", "qtd": "quantidade",
               "qtde": "quantidade", "unidade": "unidade", "un": "unidade", "preco": "preco_unitario", "preço": "preco_unitario", "preco_unitario": "preco_unitario",
               "preço_unitário": "preco_unitario", "valor_unitario": "preco_unitario", "total": "total", "valor_total": "total", "codigo_barras": "codigo_barras",
               "codigo": "codigo_barras", "código": "codigo_barras", "ean": "codigo_barras"}
_IGNORADAS = {"cpf", "documento", "cnpj", "consumidor", "nome", "cliente"}  # nunca lidas, mesmo se vierem na planilha


def q2(x):
    return Decimal(x).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)


def valor_br(texto):
    """'1.234,56' | '1234,56' | '12.5' | '12,5' -> Decimal, ou None se inválido."""
    s = str(texto or "").strip().replace("R$", "").replace(" ", "")
    if not s:
        return None
    if "," in s:
        s = s.replace(".", "").replace(",", ".")
    elif s.count(".") > 1:
        s = s.replace(".", "")
    try:
        v = Decimal(s)
    except InvalidOperation:
        return None
    return v if v.is_finite() else None


def chave_item(descricao):
    """Nome normalizado (sem acento, minúsculo, espaços únicos): é a identidade do item para lembrar pares."""
    s = unicodedata.normalize("NFKD", str(descricao or "")).encode("ascii", "ignore").decode().lower()
    return re.sub(r"\s+", " ", re.sub(r"[^a-z0-9 ]", " ", s)).strip()[:160]


def quantidade_base(quantidade, unidade):
    f, _ = _FATOR[unidade]
    return Decimal(quantidade) * f


_TAMANHO = re.compile(r"(?<![\d.,x])(\d+(?:[.,]\d+)?)\s?(kg|g|ml|lt|l)\b", re.I)
_MULTIPACK = re.compile(r"\d\s?x\s?\d", re.I)


def medida(item):
    """(quantidade na unidade-base, rótulo). Item em 'un' com tamanho na descrição ('ARROZ 5KG', 'LEITE 1L') vira kg ou l,
    para comparar marcas e embalagens diferentes; multipacks ('12x350ml') ficam por unidade."""
    un = item["unidade"]
    if un == "un" and not _MULTIPACK.search(item["descricao"]):
        m = _TAMANHO.search(item["descricao"])
        if m:
            t = valor_br(m.group(1))
            u = m.group(2).lower().replace("lt", "l")
            if t and t > 0:
                f, rot = _FATOR[u]
                return Decimal(item["quantidade"]) * t * f, rot
    f, rot = _FATOR[un]
    return Decimal(item["quantidade"]) * f, rot


def preco_por_base(preco_unitario, unidade):
    """(preço de 1 kg / 1 l / 1 un, rótulo)."""
    f, rot = _FATOR[unidade]
    return Decimal(preco_unitario) / f, rot


def ler_itens(texto):
    """Lê itens de uma colagem ou de um CSV (separador ';' , ',' ou tabulação; cabeçalho opcional).
    Sem cabeçalho a ordem é: descrição; quantidade; unidade; preço unitário; [total]; [código de barras].
    Devolve (itens, erros). Colunas de CPF/documento/nome nunca são lidas."""
    texto = (texto or "").replace("\ufeff", "").strip()
    if not texto:
        return [], ["Nenhum item informado."]
    linhas = [l for l in texto.splitlines() if l.strip()]
    amostra = linhas[0]
    sep = max((";", "\t", ","), key=lambda c: amostra.count(c)) if any(c in amostra for c in ";\t,") else ";"
    if sep == "," and all(len(l.split(",")) > 6 for l in linhas[:1]):
        sep = ","
    leitor = list(csv.reader(io.StringIO("\n".join(linhas)), delimiter=sep))
    ordem = ["descricao", "quantidade", "unidade", "preco_unitario", "total", "codigo_barras"]
    cab = [c.strip().lower() for c in leitor[0]]
    if any(c in _CABECALHOS for c in cab) and "descricao" in {_CABECALHOS.get(c) for c in cab}:
        ordem = [(_CABECALHOS.get(c) or ("ignorar" if c in _IGNORADAS else "ignorar")) for c in cab]
        leitor = leitor[1:]
    itens, erros = [], []
    for n, cols in enumerate(leitor, start=1):
        d = {}
        for k, v in zip(ordem, cols):
            if k != "ignorar" and k not in d:
                d[k] = v.strip()
        desc = (d.get("descricao") or "").strip()
        if not desc:
            erros.append(f"Linha {n}: falta a descrição.")
            continue
        qtd = valor_br(d.get("quantidade") or "1")
        un = (d.get("unidade") or "un").lower().strip().replace("lt", "l")
        pu = valor_br(d.get("preco_unitario"))
        tot = valor_br(d.get("total")) if d.get("total") else None
        if un not in UNIDADES:
            erros.append(f"Linha {n}: unidade \"{un[:6]}\" inválida (use un, kg, g, l ou ml).")
            continue
        if qtd is None or qtd <= 0:
            erros.append(f"Linha {n}: quantidade inválida.")
            continue
        if pu is None and tot is not None:
            pu = tot / qtd
        if pu is None or pu < 0:
            erros.append(f"Linha {n}: preço inválido.")
            continue
        if tot is None:
            tot = qtd * pu
        cb = re.sub(r"\D", "", d.get("codigo_barras") or "")[:20] or None
        itens.append({"descricao": desc[:160], "quantidade": qtd.quantize(Decimal("0.001")), "unidade": un,
                      "preco_unitario": pu.quantize(Decimal("0.0001")), "total": q2(tot), "codigo_barras": cb})
    if len(itens) > MAX_ITENS:
        return [], [f"No máximo {MAX_ITENS} itens por cupom."]
    return itens, erros


def agrupar_compra(itens, grupos):
    """Junta os itens de UMA compra por tipo de produto. grupos: {chave_item: nome do grupo}.
    Identidade: grupo escolhido > código de barras > nome normalizado. Preço = total gasto / quantidade na unidade-base."""
    saida = {}
    for it in itens:
        ch = chave_item(it["descricao"])
        grupo = grupos.get(ch)
        ident = ("g:" + chave_item(grupo)) if grupo else (("c:" + it["codigo_barras"]) if it.get("codigo_barras") else ("n:" + ch))
        base, rot = medida(it)
        e = saida.setdefault((ident, rot), {"nome": grupo or it["descricao"], "rotulo": rot, "gasto": Decimal(0), "qtd_base": Decimal(0), "chaves": set(), "descricoes": []})
        e["gasto"] += Decimal(it["total"])
        e["qtd_base"] += base
        e["chaves"].add(ch)
        e["descricoes"].append(it["descricao"])
    for e in saida.values():
        e["preco_base"] = (e["gasto"] / e["qtd_base"]) if e["qtd_base"] else None
    return saida


def comparar(itens_a, itens_b, grupos):
    """Compara duas compras. Devolve pares (mesma identidade e mesma unidade-base), e o que ficou sem par de cada lado."""
    a, b = agrupar_compra(itens_a, grupos), agrupar_compra(itens_b, grupos)
    pares, so_a, so_b = [], [], []
    for k, ea in a.items():
        eb = b.get(k)
        if eb and ea["preco_base"] is not None and eb["preco_base"] is not None:
            var = ((eb["preco_base"] - ea["preco_base"]) / ea["preco_base"] * 100) if ea["preco_base"] else None
            pares.append({"nome": ea["nome"], "rotulo": ea["rotulo"], "a": ea["preco_base"], "b": eb["preco_base"],
                          "variacao": (var.quantize(Decimal("0.1"), rounding=ROUND_HALF_UP) if var is not None else None),
                          "chaves": sorted(ea["chaves"] | eb["chaves"]), "descricoes": sorted(set(ea["descricoes"] + eb["descricoes"]))})
        else:
            so_a.append(ea)
    so_b = [eb for k, eb in b.items() if k not in a]
    pares.sort(key=lambda p: (p["variacao"] is None, -abs(p["variacao"] or 0)))
    return pares, so_a, so_b


def divergencias_lista(itens_lista, itens_cupom, grupos=None):
    """Compara a lista com o cupom, só para AVISAR (nada é alterado). Casa pelo nome normalizado ou pelo pareamento salvo.
    Devolve (pegos_sem_cupom, no_cupom_fora_da_lista, nao_encontrados_no_cupom)."""
    grupos = grupos or {}
    def chaves(desc):
        ch = chave_item(desc)
        return {ch, grupos.get(ch)} - {None, ""}
    def casa(a, b):
        ca, cb = chaves(a), chaves(b)
        if ca & cb:
            return True
        # 'arroz' na lista casa com 'arroz tipo 1 5kg' no cupom
        return any(x and y and (x in y or y in x) and min(len(x), len(y)) >= 4 for x in ca for y in cb)
    pegos = [i for i in itens_lista if i["estado"] == "pego"]
    nao = [i for i in itens_lista if i["estado"] == "nao_encontrado"]
    pegos_sem = [i for i in pegos if not any(casa(i["descricao"], c["descricao"]) for c in itens_cupom)]
    fora = [c for c in itens_cupom if not any(casa(i["descricao"], c["descricao"]) for i in itens_lista)]
    nao_no_cupom = [i for i in nao if any(casa(i["descricao"], c["descricao"]) for c in itens_cupom)]
    return pegos_sem, fora, nao_no_cupom

# -*- coding: utf-8 -*-
"""Cartão unificado: regras PURAS (sem banco). Em qual fatura cai uma compra, quando vence, quanto falta pagar e como conciliar
compras lançadas à mão com as linhas de uma fatura importada em PDF.

Convenção do app: o "mês da fatura" é o mês do VENCIMENTO (é assim que as faturas importadas já são identificadas).
Gasto do mês = competência (mês da fatura). Pagamento da fatura é saída de caixa: nunca é uma nova despesa."""
import calendar
import re
import unicodedata
from datetime import date

from cartao_analise import somar_meses


def mes_da_fatura(data_compra, dia_fechamento, dia_vencimento):
    """'AAAA-MM' do vencimento da fatura em que a compra cai.
    - Sem dia de vencimento OU sem dia de fechamento cadastrado: a compra cai na fatura do MESMO mês (suposição simples,
      a tela avisa para configurar o fechamento do cartão).
    - Compra até o dia do fechamento: fecha neste mês; depois: fecha no mês seguinte.
    - Se o vencimento é depois do fechamento (ex.: fecha 25, vence 28), vence no mês do fechamento; senão, no mês seguinte."""
    mes = data_compra.strftime("%Y-%m")
    if not dia_vencimento or not dia_fechamento:
        return mes
    fecha = mes if data_compra.day <= int(dia_fechamento) else somar_meses(mes, 1)
    return fecha if int(dia_vencimento) > int(dia_fechamento) else somar_meses(fecha, 1)


def vencimento_da_fatura(mes, dia_vencimento):
    """Data de vencimento da fatura do mês. Dia 31 em mês curto vira o último dia do mês. Sem dia cadastrado: dia 1."""
    ano, m = int(mes[:4]), int(mes[5:7])
    dia = int(dia_vencimento) if dia_vencimento else 1
    return date(ano, m, min(dia, calendar.monthrange(ano, m)[1]))


def situacao(total, pago):
    """'paga', 'parcial' ou 'aberta' (e o que falta). Fatura de total zero não existe como cobrança."""
    total, pago = round(float(total or 0), 2), round(float(pago or 0), 2)
    falta = round(max(total - pago, 0.0), 2)
    if total <= 0:
        return "vazia", 0.0
    if falta <= 0:
        return "paga", 0.0
    return ("parcial" if pago > 0 else "aberta"), falta


# ---------------- conciliação com a fatura importada ----------------
def _norm(s):
    s = unicodedata.normalize("NFKD", (s or "").lower())
    s = "".join(c for c in s if not unicodedata.combining(c))
    return re.sub(r"[^a-z0-9 ]", " ", s)


def _palavras(s):
    return {p for p in _norm(s).split() if len(p) >= 3 and not p.isdigit()}


def parecidas(a, b):
    """Descrições parecidas: uma contém a outra ou dividem boa parte das palavras (a fatura abrevia: 'MERCADO X SP' x 'Mercado X')."""
    na, nb = _norm(a).strip(), _norm(b).strip()
    if not na or not nb:
        return False
    if na in nb or nb in na:
        return True
    pa, pb = _palavras(a), _palavras(b)
    if not pa or not pb:
        return False
    return len(pa & pb) / min(len(pa), len(pb)) >= 0.5


def conciliar(manuais, linhas_pdf, tolerancia_dias=5):
    """Liga cada compra lançada à mão a UMA linha da fatura importada. Cada linha só serve a uma compra.
    manuais: [{id, valor, data(date), descricao, parcela_atual, parcela_total}]
    linhas_pdf: [{id, valor, data_iso(date|None), descricao, parcela_atual, parcela_total}] (só débitos)
    Regras: o valor tem que ser igual, no centavo. Parcelada: mesma parcela (n/total) e descrição parecida (a data da fatura é a da compra
    original, então não vale para as parcelas seguintes). À vista: data até `tolerancia_dias` de diferença e descrição parecida."""
    usadas, pares = set(), []
    for m in sorted(manuais, key=lambda x: (x["data"], x["id"])):
        melhor = None
        for l in linhas_pdf:
            if l["id"] in usadas or round(float(l["valor"]), 2) != round(float(m["valor"]), 2):
                continue
            parcelada = bool(m.get("parcela_total") and m["parcela_total"] > 1)
            if parcelada:
                if (l.get("parcela_atual"), l.get("parcela_total")) != (m.get("parcela_atual"), m.get("parcela_total")) or not parecidas(m["descricao"], l["descricao"]):
                    continue
                dist = 0
            else:
                if l.get("parcela_total") and l["parcela_total"] > 1:
                    continue
                if not l.get("data_iso") or abs((l["data_iso"] - m["data"]).days) > tolerancia_dias or not parecidas(m["descricao"], l["descricao"]):
                    continue
                dist = abs((l["data_iso"] - m["data"]).days)
            if melhor is None or dist < melhor[0]:
                melhor = (dist, l["id"])
        if melhor:
            usadas.add(melhor[1])
            pares.append((m["id"], melhor[1]))
    return pares


def sugerir_mes_vencimento(data_ref, dia_fechamento, dia_vencimento, ultima_mes=None, ultima_dia=None, ultima_previa=False):
    """Quando o PDF não traz o vencimento (prévia/parcial). Devolve (mes 'AAAA-MM', vencimento 'AAAA-MM-DD', origem) ou (None, None, None).
    Ordem: fatura anterior do cartão (+1 mês) > fechamento/vencimento cadastrados no cartão > mês seguinte à data da prévia."""
    if ultima_mes:
        if ultima_previa:  # a última é uma prévia: esta é, em geral, a mesma fatura mais atualizada
            return ultima_mes, vencimento_da_fatura(ultima_mes, ultima_dia or dia_vencimento or 8), "a prévia anterior deste cartão (a mesma fatura, mais atualizada)"
        mes = somar_meses(ultima_mes, 1)
        return mes, vencimento_da_fatura(mes, ultima_dia or dia_vencimento or 8), "a fatura anterior deste cartão"
    if data_ref and dia_fechamento and dia_vencimento:
        mes = mes_da_fatura(data_ref, dia_fechamento, dia_vencimento)
        return mes, vencimento_da_fatura(mes, dia_vencimento), "o fechamento e o vencimento cadastrados no cartão"
    if data_ref:
        mes = somar_meses(data_ref.strftime("%Y-%m"), 1)
        return mes, vencimento_da_fatura(mes, dia_vencimento or 8), "o mês seguinte à data da prévia (cadastre fechamento e vencimento no cartão para acertar)"
    return None, None, None


def fatura_do_pagamento(faturas_do_cartao, data_pag, janela=10):
    """A fatura que um pagamento quita: do MESMO cartão (quem chama já filtra) e com vencimento a até `janela` dias da data do pagamento.
    Nunca devolve 'a fatura que existir': se nenhuma bate, devolve None."""
    cand = [f for f in faturas_do_cartao if f.get("vencimento") and abs((f["vencimento"] - data_pag).days) <= janela]
    return min(cand, key=lambda f: abs((f["vencimento"] - data_pag).days)) if cand else None


def competencia_do_pagamento(data_pag, dia_vencimento):
    """Competência (mês do vencimento) a que um pagamento sem fatura cadastrada provavelmente se refere: o vencimento do cartão mais perto da data."""
    base = data_pag.strftime("%Y-%m")
    if not dia_vencimento:
        return base
    melhor = min((somar_meses(base, d) for d in (-1, 0, 1)), key=lambda m: abs((vencimento_da_fatura(m, dia_vencimento) - data_pag).days))
    return melhor

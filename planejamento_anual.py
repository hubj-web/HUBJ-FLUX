# -*- coding: utf-8 -*-
"""Planejamento anual: só junta o que já existe (renda e limites em `planejamentos`, fixos e cartão do Planejamento mensal).
Nada aqui grava dado novo por conta própria; as ações em lote usam os mesmos registros da tela Planejamento."""
from cartao_analise import somar_meses


def montar(ano, meses_visao, variavel_por_mes, realizado_por_mes):
    """meses_visao: 12 itens de visao_mensal (jan..dez). variavel_por_mes: {mes: soma dos limites de despesa}.
    realizado_por_mes: {mes: {'receitas','despesas','tem'}}. Devolve linhas por mês + totais e médias do ano."""
    linhas, acumulado = [], 0.0
    for m in meses_visao:
        renda = float(m["renda"] or 0)
        fixos, parcelas = float(m["total_fixos"]), float(m["cartao"]["total"])
        variavel = round(float(variavel_por_mes.get(m["mes"], 0)), 2)
        saida = round(fixos + parcelas + variavel, 2)
        livre_sem_var = round(renda - fixos - parcelas, 2)
        livre = round(renda - fixos - parcelas - variavel, 2)
        acumulado = round(acumulado + livre, 2)
        r = realizado_por_mes.get(m["mes"]) or {}
        tem = bool(r.get("tem"))
        linhas.append({"mes": m["mes"], "renda": renda, "tem_renda": m["renda"] is not None, "fixos": fixos, "parcelas": parcelas, "variavel": variavel,
                       "saida": saida, "livre_sem_variavel": livre_sem_var, "livre": livre, "acumulado": acumulado, "negativo": livre < 0,
                       "tem_realizado": tem, "real_entradas": round(float(r.get("receitas", 0)), 2) if tem else None,
                       "real_saidas": round(float(r.get("despesas", 0)), 2) if tem else None,
                       "real_saldo": round(float(r.get("receitas", 0)) - float(r.get("despesas", 0)), 2) if tem else None,
                       "dif_saidas": round(float(r.get("despesas", 0)) - saida, 2) if tem else None})
    chaves = ("renda", "fixos", "parcelas", "variavel", "saida", "livre_sem_variavel", "livre")
    totais = {k: round(sum(l[k] for l in linhas), 2) for k in chaves}
    medias = {k: round(totais[k] / 12, 2) for k in chaves}
    meses_real = [l for l in linhas if l["tem_realizado"]]
    totais["real_entradas"] = round(sum(l["real_entradas"] for l in meses_real), 2)
    totais["real_saidas"] = round(sum(l["real_saidas"] for l in meses_real), 2)
    totais["real_saldo"] = round(totais["real_entradas"] - totais["real_saidas"], 2)
    totais["acumulado"] = linhas[-1]["acumulado"] if linhas else 0.0
    return {"ano": ano, "linhas": linhas, "totais": totais, "medias": medias, "meses_negativos": [l["mes"] for l in linhas if l["negativo"]]}


def meses_do_ano(ano):
    return [f"{ano}-{i:02d}" for i in range(1, 13)]

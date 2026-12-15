# -*- coding: utf-8 -*-
"""Bloco "Seu dinheiro hoje" do Início: saldo por conta, guardado, comprometido e o que de fato dá para gastar.
Definição fechada: disponível = saldo das contas de USO DIÁRIO − comprometido do mês. O guardado fica fora e aparece separado."""
from datetime import date, timedelta

import cartao_fatura_db
import contas_db
import db
import modulos
from cartao_analise import somar_meses


def calcular(org_id, hoje, planejamento_meses):
    """planejamento_meses: lista de meses de mensal.carregar_planejamento (cada um com 'mes', 'comprometido', 'fixos', 'cartao')."""
    mes0 = hoje.strftime("%Y-%m")
    contas = []
    for c in db.listar_contas_bancarias(org_id):
        contas.append({"id": c["id"], "nome": c["nome"], "tipo": c["tipo"], "guardado": bool(c.get("guardado")), "saldo": round(float(db.saldo_atual_conta(c["id"], org_id) or 0), 2)})
    total = round(sum(c["saldo"] for c in contas), 2)
    guardado = round(sum(c["saldo"] for c in contas if c["guardado"]), 2)
    uso_diario = round(sum(c["saldo"] for c in contas if not c["guardado"]), 2)
    atual = next((m for m in planejamento_meses if m["mes"] == mes0), None)
    comprometido_mes = round(float(atual["comprometido"]), 2) if atual else 0.0
    futuro_cartao = round(sum(float(m["cartao"]["total"]) for m in planejamento_meses if m["mes"] > mes0), 2)

    venc = []
    if atual:
        for i in atual["fixos"]:
            d = date(int(mes0[:4]), int(mes0[5:]), int(i["dia"]))
            venc.append({"nome": i["nome"], "data": d, "valor": float(i["valor"]), "origem": "Gasto fixo", "vencido": d < hoje})
    prox = next((m for m in planejamento_meses if m["mes"] == somar_meses(mes0, 1)), None)
    if prox:
        for i in prox["fixos"]:
            d = date(int(prox["mes"][:4]), int(prox["mes"][5:]), int(i["dia"]))
            if d <= hoje + timedelta(days=30):
                venc.append({"nome": i["nome"], "data": d, "valor": float(i["valor"]), "origem": "Gasto fixo", "vencido": False})
    for f in cartao_fatura_db.faturas(org_id):
        if f["falta"] > 0 and f["vencimento"] <= hoje + timedelta(days=30):
            venc.append({"nome": f"Fatura {f['cartao_nome']}", "data": f["vencimento"], "valor": f["falta"], "origem": "Cartão", "vencido": f["vencimento"] < hoje})
    if modulos.modulo_ativo(org_id, "contas_pagar_receber"):
        for t in contas_db.listar_titulos(org_id, "pagar", "abertos", hoje, ate=hoje + timedelta(days=30)):
            venc.append({"nome": t.get("descricao") or t.get("parceiro_nome") or "Conta a pagar", "data": t["vencimento"], "valor": float(t["valor"]), "origem": "Conta a pagar", "vencido": t["vencimento"] < hoje})
    venc.sort(key=lambda v: (v["data"], v["nome"]))
    return {"contas": contas, "total": total, "guardado": guardado, "uso_diario": uso_diario, "comprometido_mes": comprometido_mes, "futuro_cartao": futuro_cartao,
            "disponivel": round(uso_diario - comprometido_mes, 2), "vencimentos": venc[:8], "tem_contas": bool(contas)}

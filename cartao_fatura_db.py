# -*- coding: utf-8 -*-
"""Cartão unificado: faturas (derivadas das compras lançadas e das importadas), pagamento, limite e comprometido."""
from datetime import date

import cartao_fatura as cf
import db
import cartao_analise
from cartao_analise import somar_meses


def _hoje_mes():
    return date.today().strftime("%Y-%m")


def faturas(org_id):
    """Uma linha por cartão e mês de fatura que ainda importa, da mais antiga para a mais nova.
    - 'manual': montada pelas compras lançadas à mão (lançamentos com fatura_mes).
    - 'importada': a fatura do PDF (vale o total dela; a compra lançada à mão que bate com ela fica só conciliada, nunca soma de novo).
    Faturas importadas de meses que já passaram só aparecem se o app tiver pagamento registrado para elas."""
    manual = {(r["cartao_id"], r["fatura_mes"]): r for r in db.query_all(
        """SELECT cartao_id, fatura_mes, SUM(valor) AS total, COUNT(*) AS n FROM lancamentos
           WHERE organizacao_id = %s AND tipo = 'despesa' AND cartao_id IS NOT NULL AND fatura_mes IS NOT NULL
           GROUP BY cartao_id, fatura_mes""", (org_id,))}
    pdf = {(r["cartao_id"], r["mes_referencia"]): r for r in db.query_all(
        """SELECT f.cartao_id, f.mes_referencia, f.valor_total, f.vencimento, f.previa FROM faturas f JOIN cartoes c ON c.id = f.cartao_id
           WHERE c.organizacao_id = %s""", (org_id,))}
    pagos = {(r["cartao_id"], r["mes_referencia"]): float(r["pago"]) for r in db.query_all(
        "SELECT cartao_id, mes_referencia, SUM(valor) AS pago FROM pagamentos_fatura WHERE organizacao_id = %s GROUP BY cartao_id, mes_referencia", (org_id,))}
    cartoes = {c["id"]: c for c in db.query_all("SELECT id, nome, dia_vencimento, dia_fechamento, limite_total FROM cartoes WHERE organizacao_id = %s", (org_id,))}
    hoje = _hoje_mes()
    out = []
    for chave in sorted(set(manual) | set(pdf), key=lambda k: (k[1], k[0])):
        cid, mes = chave
        if cid not in cartoes:
            continue
        if chave in pdf:
            if mes < hoje and chave not in pagos and chave not in manual:
                continue
            total, origem = float(pdf[chave]["valor_total"] or 0), "importada"
            venc = pdf[chave]["vencimento"] or cf.vencimento_da_fatura(mes, cartoes[cid]["dia_vencimento"])
        else:
            total, origem = float(manual[chave]["total"]), "manual"
            venc = cf.vencimento_da_fatura(mes, cartoes[cid]["dia_vencimento"])
        pago = pagos.get(chave, 0.0)
        sit, falta = cf.situacao(total, pago)
        if sit == "vazia" and pago == 0:
            continue
        out.append({"cartao_id": cid, "cartao_nome": cartoes[cid]["nome"], "mes": mes, "vencimento": venc, "total": round(total, 2), "pago": round(pago, 2),
                    "falta": falta, "situacao": sit, "origem": origem, "n": int(manual[chave]["n"]) if chave in manual else 0,
                    "vencida": sit in ("aberta", "parcial") and venc < date.today()})
    return out


def fatura(org_id, cartao_id, mes):
    return next((f for f in faturas(org_id) if f["cartao_id"] == cartao_id and f["mes"] == mes), None)


def parcelas_da_fatura(org_id, cartao_id, mes):
    return db.query_all(
        """SELECT l.id, l.data, l.descricao, l.valor, l.parcela_atual, l.parcela_total, l.grupo_parcelamento_id, l.conciliado_fatura_id
           FROM lancamentos l WHERE l.organizacao_id = %s AND l.cartao_id = %s AND l.fatura_mes = %s AND l.tipo = 'despesa' ORDER BY l.data, l.id""",
        (org_id, cartao_id, mes))


def pagamentos_da_fatura(org_id, cartao_id, mes):
    return db.query_all(
        """SELECT p.*, cb.nome AS conta_nome FROM pagamentos_fatura p JOIN contas_bancarias cb ON cb.id = p.conta_bancaria_id
           WHERE p.organizacao_id = %s AND p.cartao_id = %s AND p.mes_referencia = %s ORDER BY p.data, p.id""", (org_id, cartao_id, mes))


def pagar(org_id, cartao_id, mes, conta_id, valor, data, descricao, usuario_id):
    """Registra o pagamento (total ou parcial). Devolve (ok, mensagem). Nunca cria despesa: só tira dinheiro da conta."""
    if not db.cartao_da_organizacao(cartao_id, org_id):
        return False, "Cartão não encontrado."
    conta = db.conta_da_organizacao(conta_id, org_id)
    if not conta:
        return False, "Escolha a conta de onde sai o pagamento."
    f = fatura(org_id, cartao_id, mes)
    if not f:
        return False, "Fatura não encontrada."
    try:
        valor = round(float(valor), 2)
    except (TypeError, ValueError):
        return False, "Informe o valor do pagamento."
    if valor <= 0:
        return False, "O valor do pagamento precisa ser maior que zero."
    if valor > f["falta"] + 0.004:
        return False, "O valor é maior do que falta pagar nesta fatura (falta R$ " + f"{f['falta']:,.2f}".replace(",", "X").replace(".", ",").replace("X", ".") + ")."
    db.execute("""INSERT INTO pagamentos_fatura (organizacao_id, cartao_id, mes_referencia, conta_bancaria_id, valor, data, descricao, criado_por)
                  VALUES (%s, %s, %s, %s, %s, %s, %s, %s)""", (org_id, cartao_id, mes, conta, valor, data, (descricao or None), usuario_id))
    return True, "ok"


def excluir_pagamento(org_id, pagamento_id):
    return db.execute("DELETE FROM pagamentos_fatura WHERE id = %s AND organizacao_id = %s RETURNING id", (pagamento_id, org_id)) is not None


def limite_detalhe(org_id):
    """Limite usado de cada cartão, com a composição:
    - 'abertas': o que falta pagar das faturas abertas/parciais (importadas e lançadas à mão, de qualquer mês);
    - 'futuras': parcelas futuras conhecidas das faturas importadas, em meses depois da última fatura importada do cartão.
      Se o mês já tem fatura, vale o MAIOR entre a fatura e a projeção (nunca a soma): só entra o que a projeção tem a mais.
    {cartao_id: {abertas: [faturas], total_abertas, futuras: [{mes, projetado, ja_na_fatura, extra}], total_futuras, utilizado}}"""
    todas = faturas(org_id)
    ultimos = {r["cartao_id"]: r["ultimo"] for r in db.query_all(
        "SELECT f.cartao_id, MAX(f.mes_referencia) AS ultimo FROM faturas f JOIN cartoes c ON c.id = f.cartao_id WHERE c.organizacao_id = %s GROUP BY f.cartao_id", (org_id,))}
    linhas = {}
    for r in db.compras_parceladas_cartao(org_id):
        linhas.setdefault(r["cartao_id"], []).append(r)
    out = {}
    for cid in {f["cartao_id"] for f in todas} | set(linhas):
        abertas = [f for f in todas if f["cartao_id"] == cid and f["situacao"] in ("aberta", "parcial") and f["falta"] > 0]
        por_mes = {f["mes"]: f for f in todas if f["cartao_id"] == cid}
        futuras = []
        for m in cartao_analise.projetar_parcelas(linhas.get(cid, []), ultimos.get(cid) or "0000-00", None):
            f = por_mes.get(m["mes"])
            ja = round(f["falta"], 2) if f and f["situacao"] in ("aberta", "parcial") else 0.0
            extra = round(max(0.0, m["total"] - ja), 2)
            if extra > 0:
                futuras.append({"mes": m["mes"], "projetado": m["total"], "ja_na_fatura": ja, "extra": extra})
        ta, tf = round(sum(f["falta"] for f in abertas), 2), round(sum(x["extra"] for x in futuras), 2)
        out[cid] = {"abertas": abertas, "total_abertas": ta, "futuras": futuras, "total_futuras": tf, "utilizado": round(ta + tf, 2)}
    return out


def limite_utilizado(org_id):
    """{cartao_id: R$ utilizado do limite} (faturas abertas + parcelas futuras conhecidas). Ver limite_detalhe."""
    return {cid: d["utilizado"] for cid, d in limite_detalhe(org_id).items()}


def comprometido_por_mes(org_id):
    """Para o Planejamento mensal: {mes de caixa: {total, itens}} das faturas lançadas à mão que ainda faltam pagar.
    Fatura de mês que já passou e não foi paga cai no mês atual (está vencida). Fatura importada não entra aqui (o planejamento já a conhece)."""
    hoje = _hoje_mes()
    out = {}
    for f in faturas(org_id):
        if f["origem"] != "manual" or f["falta"] <= 0:
            continue
        mes = max(f["mes"], hoje)
        d = out.setdefault(mes, {"total": 0.0, "itens": []})
        d["total"] = round(d["total"] + f["falta"], 2)
        for p in parcelas_da_fatura(org_id, f["cartao_id"], f["mes"]):
            d["itens"].append({"descricao": p["descricao"] or f["cartao_nome"], "parcela": f"{p['parcela_atual']}/{p['parcela_total']}" if p["parcela_total"] else "",
                               "valor": float(p["valor"]), "destino": None})
        if f["pago"] > 0:
            d["itens"].append({"descricao": f"Já pago na fatura de {f['cartao_nome']}", "parcela": "", "valor": -f["pago"], "destino": None})
        if f["mes"] < hoje:
            d["itens"].append({"descricao": f"Fatura de {f['mes']} em atraso ({f['cartao_nome']})", "parcela": "", "valor": 0.0, "destino": None})
    return out


def conciliar_importacao(org_id, cartao_id, fatura_id, mes):
    """Depois de importar o PDF: liga as compras lançadas à mão desta fatura às linhas dela (sem duplicar). Devolve (conciliadas, sem_par)."""
    manuais = [{"id": r["id"], "valor": float(r["valor"]), "data": r["data"], "descricao": r["descricao"] or "", "parcela_atual": r["parcela_atual"], "parcela_total": r["parcela_total"]}
               for r in db.query_all("""SELECT id, valor, data, descricao, parcela_atual, parcela_total FROM lancamentos WHERE organizacao_id = %s AND cartao_id = %s
                                        AND fatura_mes = %s AND tipo = 'despesa' AND conciliado_fatura_id IS NULL""", (org_id, cartao_id, mes))]
    if not manuais:
        return 0, 0
    linhas = [{"id": r["id"], "valor": float(r["valor"]), "data_iso": r["data_iso"], "descricao": r["fornecedor"] or r["descricao"] or "",
               "parcela_atual": r["parcela_atual"], "parcela_total": r["parcela_total"]}
              for r in db.query_all("""SELECT id, valor, data_iso, descricao, fornecedor, parcela_atual, parcela_total FROM lancamentos_cartao
                                       WHERE fatura_id = %s AND sinal = 'D' AND COALESCE(tipo, '') NOT IN ('SALDO_ANTERIOR', 'PAGAMENTO')""", (fatura_id,))]
    pares = cf.conciliar(manuais, linhas)
    for manual_id, _ in pares:
        db.execute("UPDATE lancamentos SET conciliado_fatura_id = %s WHERE id = %s AND organizacao_id = %s", (fatura_id, manual_id, org_id))
    return len(pares), len(manuais) - len(pares)


def simular_conciliacao(org_id, cartao_id, mes, transacoes):
    """Prévia da importação: quantas compras lançadas à mão seriam reconhecidas nesta fatura (sem gravar nada).
    transacoes: linhas lidas do PDF ({valor, sinal, data_iso(str|None), descricao, parcela_atual, parcela_total, tipo})."""
    from datetime import date as _d
    manuais = [{"id": r["id"], "valor": float(r["valor"]), "data": r["data"], "descricao": r["descricao"] or "", "parcela_atual": r["parcela_atual"], "parcela_total": r["parcela_total"]}
               for r in db.query_all("""SELECT id, valor, data, descricao, parcela_atual, parcela_total FROM lancamentos WHERE organizacao_id = %s AND cartao_id = %s
                                        AND fatura_mes = %s AND tipo = 'despesa' AND conciliado_fatura_id IS NULL""", (org_id, cartao_id, mes))]
    if not manuais:
        return 0, 0
    linhas = []
    for i, t in enumerate(transacoes):
        if t.get("sinal") != "D" or (t.get("tipo") or "") in ("SALDO_ANTERIOR", "PAGAMENTO"):
            continue
        di = t.get("data_iso")
        linhas.append({"id": i, "valor": float(t["valor"]), "data_iso": _d.fromisoformat(di) if di else None, "descricao": t.get("fornecedor") or t.get("descricao") or "",
                       "parcela_atual": t.get("parcela_atual"), "parcela_total": t.get("parcela_total")})
    pares = cf.conciliar(manuais, linhas)
    return len(pares), len(manuais) - len(pares)


def fatura_existente(org_id, cartao_id, mes):
    """A fatura já importada deste cartão e mês, com quantidade de lançamentos e total lido (ou None)."""
    return db.query_one("""SELECT f.id, f.mes_referencia, f.valor_total, f.previa, f.arquivo_origem, f.importado_em,
                                  (SELECT COUNT(*) FROM lancamentos_cartao lc WHERE lc.fatura_id = f.id) AS n
                           FROM faturas f JOIN cartoes c ON c.id = f.cartao_id WHERE c.organizacao_id = %s AND c.id = %s AND f.mes_referencia = %s""",
                        (org_id, cartao_id, mes))


def fatura_parecida_em_outro_mes(org_id, cartao_id, mes, total, n):
    """Mesma fatura (mesmo total e mesma quantidade) já importada em OUTRO mês do mesmo cartão: sinal de mês digitado errado."""
    if total is None:
        return None
    return db.query_one("""SELECT f.mes_referencia FROM faturas f JOIN cartoes c ON c.id = f.cartao_id
                           WHERE c.organizacao_id = %s AND c.id = %s AND f.mes_referencia <> %s AND f.valor_total = %s
                             AND (SELECT COUNT(*) FROM lancamentos_cartao lc WHERE lc.fatura_id = f.id) = %s LIMIT 1""", (org_id, cartao_id, mes, total, n))

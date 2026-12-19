"""Reclassificar um lançamento JÁ importado (sem reimportar): receita que na verdade é transferência interna, ou receita dividida em
recorrente + não recorrente. Mostra o efeito nas receitas do mês e nos saldos ANTES de salvar. Tudo numa transação."""
from flask import Blueprint, render_template, request, redirect, url_for, flash, g

import alertas
import db
import extrato_import as xi
from auth import login_required, requer_organizacao

reclass_bp = Blueprint("reclass", __name__)


def _brl(v):
    return "R$ " + f"{float(v):,.2f}".replace(",", "X").replace(".", ",").replace("X", ".")


def _lancamento(lid, org_id):
    l = db.query_one("""SELECT id, data, tipo, valor, descricao, categoria_id, forma_pagamento_id, conta_bancaria_id, observacao, cartao_id, transferencia_id, pessoa_id
                        FROM lancamentos WHERE id = %s AND organizacao_id = %s""", (lid, org_id))
    ok = l and l["tipo"] == "receita" and l["conta_bancaria_id"] and not l["cartao_id"] and not l["transferencia_id"]
    return l if ok else None


def _efeito(l, org_id, modo, contra, p1):
    mes = l["data"].strftime("%Y-%m")
    tot = db.totais_mes(org_id, mes)
    v = round(float(l["valor"]), 2)
    conta = l["conta_bancaria_id"]
    e = {"mes": mes, "rec_antes": round(tot["receitas"], 2), "valor": v}
    nomes = {c["id"]: c["nome"] for c in db.listar_contas_bancarias(org_id)}
    e["saldos"] = []
    if modo == "transferencia":
        e["rec_depois"] = round(tot["receitas"] - v, 2)
        for cid, delta in ((contra, -v), (conta, 0.0)):
            a = float(db.saldo_atual_conta(cid, org_id) or 0)
            e["saldos"].append({"conta": nomes.get(cid, "?"), "antes": a, "depois": round(a + delta, 2)})
        e["texto"] = "A receita sai das receitas do mês e vira transferência entre contas (não conta como receita nem gasto). O saldo da conta de destino não muda; só a conta de origem diminui."
    else:
        e["rec_depois"] = e["rec_antes"]
        a = float(db.saldo_atual_conta(conta, org_id) or 0)
        e["saldos"].append({"conta": nomes.get(conta, "?"), "antes": a, "depois": a})
        e["texto"] = f"O lançamento vira {_brl(p1)} (recorrente) + {_brl(round(v - p1, 2))} (não recorrente, em “Outras receitas”). O total de receitas e o saldo da conta não mudam."
    return e


@reclass_bp.route("/extrato/reclassificar/<int:lid>", methods=["GET", "POST"])
@login_required
@requer_organizacao
def reclassificar(lid):
    org_id, uid = g.usuario_atual["organizacao_id"], g.usuario_atual["id"]
    l = _lancamento(lid, org_id)
    if not l:
        flash("Só dá para reclassificar uma receita lançada em conta bancária (que não seja de cartão nem transferência).", "erro")
        return redirect(url_for("lanc.extrato"))
    contas = [c for c in db.listar_contas_bancarias(org_id)]
    cats = [c for c in db.listar_categorias(org_id) if c["tipo"] in ("receita", "ambos")]
    outras = next((c for c in cats if xi.norm(c["nome"]) == "outras receitas"), None)
    ctx = dict(l=l, contas=[c for c in contas if c["id"] != l["conta_bancaria_id"]], cats=cats, brl=_brl, efeito=None, etapa="escolher", form=request.form)
    if request.method == "GET":
        return render_template("reclassificar_lancamento.html", **ctx)
    modo = request.form.get("modo")
    v = round(float(l["valor"]), 2)
    contra = int(request.form["contra"]) if (request.form.get("contra") or "").isdigit() else None
    p1 = xi.parse_valor(request.form.get("parte")) if request.form.get("parte") else None
    cat1 = int(request.form["cat1"]) if (request.form.get("cat1") or "").isdigit() else l["categoria_id"]
    erro = None
    if modo == "transferencia":
        if contra not in {c["id"] for c in ctx["contas"]}:
            erro = "Escolha a conta de origem (entre as contas do sistema)."
    elif modo == "dividir":
        if not p1 or not (0 < p1 < v):
            erro = f"A parte recorrente precisa ser maior que zero e menor que {_brl(v)}."
        elif not outras:
            erro = "Não encontrei a categoria “Outras receitas” para o excedente."
        elif cat1 not in {c["id"] for c in cats}:
            erro = "Escolha a categoria da parte recorrente."
    else:
        erro = "Escolha o que fazer com este lançamento."
    if erro:
        flash(erro, "erro")
        return render_template("reclassificar_lancamento.html", **ctx)
    p1 = round(p1, 2) if p1 else None
    if request.form.get("etapa") != "salvar":
        ctx.update(etapa="confirmar", efeito=_efeito(l, org_id, "transferencia" if modo == "transferencia" else "dividir", contra, p1), modo=modo, contra=contra, p1=p1, cat1=cat1,
                   p2=round(v - p1, 2) if p1 else None, nome_contra=next((c["nome"] for c in contas if c["id"] == contra), None),
                   nome_conta=next((c["nome"] for c in contas if c["id"] == l["conta_bancaria_id"]), None))
        return render_template("reclassificar_lancamento.html", **ctx)
    conn = db.get_conn()
    try:
        with conn.cursor() as cur:
            if modo == "transferencia":
                cur.execute("DELETE FROM lancamentos WHERE id = %s AND organizacao_id = %s AND tipo = 'receita'", (lid, org_id))
                cur.execute("""INSERT INTO transferencias_contas (organizacao_id, conta_origem_id, conta_destino_id, valor, data, descricao, criado_por)
                               VALUES (%s, %s, %s, %s, %s, %s, %s)""", (org_id, contra, l["conta_bancaria_id"], v, l["data"], (l["descricao"] or "")[:500], uid))
                msg = f"Reclassificado: {_brl(v)} virou transferência entre contas e saiu das receitas do mês."
            else:
                cur.execute("UPDATE lancamentos SET valor = %s, categoria_id = %s WHERE id = %s AND organizacao_id = %s", (p1, cat1, lid, org_id))
                cur.execute("""INSERT INTO lancamentos (organizacao_id, data, tipo, valor, descricao, categoria_id, forma_pagamento_id, conta_bancaria_id, pessoa_id, observacao, criado_por, criado_em)
                               VALUES (%s, %s, 'receita', %s, %s, %s, %s, %s, %s, 'receita não recorrente', %s, now())""",
                            (org_id, l["data"], round(v - p1, 2), ((l["descricao"] or "") + " — excedente não recorrente")[:500], outras["id"], l["forma_pagamento_id"], l["conta_bancaria_id"], l["pessoa_id"], uid))
                msg = f"Reclassificado: {_brl(p1)} recorrente + {_brl(round(v - p1, 2))} não recorrente (Outras receitas). O total de receitas não mudou."
        conn.commit()
    except Exception:
        conn.rollback()
        flash("Não consegui reclassificar, então nada foi alterado.", "erro")
        return render_template("reclassificar_lancamento.html", **ctx)
    alertas.registrar_acao(org_id, g.usuario_atual, "lançamento reclassificado", f"{l['descricao']} — {_brl(v)}", url_for("lanc.extrato", todos=1))
    flash(msg, "sucesso")
    return redirect(url_for("lanc.extrato", todos=1))

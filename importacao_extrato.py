# -*- coding: utf-8 -*-
"""Importação de extrato bancário em lote (CSV e OFX), com prévia editável. Nada é gravado antes da confirmação."""
import json
import re
import uuid
from datetime import date, timedelta

from flask import Blueprint, Response, render_template, request, redirect, url_for, flash, g

import alertas
import cartao_analise
import cartao_fatura as cf
from cartao_analise import rotulo_mes
import cartao_fatura_db
import categorias_cartao
import db
import extrato_import as xi
from auth import login_required, requer_organizacao

impext_bp = Blueprint("impext", __name__, url_prefix="/extrato/importar")
_pendentes = {}
TIPOS = [("receita", "Receita"), ("despesa", "Despesa"), ("transferencia", "Transferência entre contas"), ("pagamento_fatura", "Pagamento de fatura"), ("compra_cartao", "Compra no cartão")]
MAX_LINHAS = 2000


def _brl(v):
    return f"R$ {float(v):,.2f}".replace(",", "X").replace(".", ",").replace("X", ".")


def _pend(token):
    p = _pendentes.get(token)
    return p if p and p["org"] == g.usuario_atual["organizacao_id"] else None


def _por_nome(itens, nome, campo="nome"):
    n = xi.norm(nome)
    if not n:
        return None
    exato = [i for i in itens if xi.norm(i[campo]) == n]
    if exato:
        return exato[0]
    parcial = [i for i in itens if n in xi.norm(i[campo]) or xi.norm(i[campo]) in n]
    return parcial[0] if len(parcial) == 1 else None


# ---------- upload ----------

@impext_bp.route("/", methods=["GET", "POST"])
@login_required
@requer_organizacao
def upload():
    org_id = g.usuario_atual["organizacao_id"]
    contas = db.listar_contas_bancarias(org_id)
    if request.method == "GET":
        return render_template("extrato_importar.html", contas=contas, formas=db.listar_formas_pagamento(org_id), hoje=date.today().isoformat())
    f = request.files.get("arquivo")
    if not f or not f.filename:
        flash("Escolha o arquivo do extrato (CSV ou OFX).", "erro")
        return redirect(url_for("impext.upload"))
    nome = f.filename.lower()
    if not nome.endswith((".csv", ".ofx", ".txt")):
        flash("Por enquanto aceito arquivos CSV e OFX. Para PDF de fatura de cartão use Cartão › Importar fatura.", "erro")
        return redirect(url_for("impext.upload"))
    conta_padrao = next((c for c in contas if str(c["id"]) == request.form.get("conta_id")), None)
    if not conta_padrao:
        flash("Escolha a conta do extrato (a conta em que estes lançamentos aconteceram).", "erro")
        return redirect(url_for("impext.upload"))
    conteudo = f.read()
    formato = "ofx" if nome.endswith(".ofx") or b"<OFX" in conteudo[:2000].upper() else "csv"
    pend = {"org": g.usuario_atual["organizacao_id"], "arquivo": f.filename, "formato": formato, "conta_padrao": conta_padrao["id"],
            "forma_padrao": int(request.form["forma_id"]) if (request.form.get("forma_id") or "").isdigit() else None, "over": {}, "saldo_arq": None}
    saldo_inf = xi.parse_valor(request.form.get("saldo_final"))
    if saldo_inf is not None:
        pend["saldo_arq"] = {"valor": saldo_inf, "data": xi.parse_data(request.form.get("saldo_data")), "origem": "informado por você"}
    try:
        if formato == "ofx":
            o = xi.ler_ofx(conteudo)
            pend["linhas"] = o["linhas"]
            if o["saldo"] and not pend["saldo_arq"]:
                pend["saldo_arq"] = {**o["saldo"], "origem": "do arquivo OFX"}
        else:
            dados = xi.ler_csv(conteudo)
            pend["dados"], pend["mapa"] = dados, xi.sugerir_mapeamento(dados["colunas"])
            pend["linhas"] = xi.linhas_do_csv(dados, pend["mapa"])
    except Exception:
        flash("Não consegui ler este arquivo. Confira se é um extrato CSV ou OFX e tente de novo.", "erro")
        return redirect(url_for("impext.upload"))
    if not pend["linhas"]:
        flash("Não encontrei nenhum lançamento neste arquivo.", "erro")
        return redirect(url_for("impext.upload"))
    if len(pend["linhas"]) > MAX_LINHAS:
        flash(f"O arquivo tem {len(pend['linhas'])} linhas; importe em partes de até {MAX_LINHAS}.", "erro")
        return redirect(url_for("impext.upload"))
    token = str(uuid.uuid4())
    _pendentes[token] = pend
    return redirect(url_for("impext.previa", token=token))


@impext_bp.route("/modelo.csv")
@login_required
@requer_organizacao
def modelo():
    return Response("\ufeff" + xi.MODELO_CSV, mimetype="text/csv", headers={"Content-Disposition": "attachment; filename=modelo_extrato_hubj_flux.csv"})


# ---------- resolução das linhas (sugestões, pares, duplicidades) ----------

def _id(v):
    return int(v) if str(v or "").isdigit() else None


def _resolver(pend, org_id):
    contas = [dict(c) for c in db.listar_contas_bancarias(org_id)]
    cartoes = [dict(c) for c in db.listar_cartoes(org_id)]
    cats = [dict(c) for c in db.listar_categorias(org_id)]
    formas = [dict(f) for f in db.listar_formas_pagamento(org_id)]
    regras = db.listar_regras_fornecedor(org_id)
    outros = {"despesa": next((c for c in cats if xi.norm(c["nome"]) == "outros"), None), "receita": next((c for c in cats if xi.norm(c["nome"]) in ("outras receitas", "outros")), None)}
    forma_cartao = next((f for f in formas if "cartao" in xi.norm(f["nome"])), None)
    nomes_espaco = [r["nome"] for r in db.query_all("SELECT nome FROM pessoas WHERE organizacao_id = %s", (org_id,))] \
        + [r["nome"] for r in db.query_all("SELECT nome FROM usuarios WHERE organizacao_id = %s", (org_id,)) if r["nome"]] + [c["nome"] for c in contas]
    itens = []
    for L in pend["linhas"]:
        o = pend["over"].get(L["n"], {})
        it = {"n": L["n"], "data": L["data"], "descricao": L["descricao"], "valor": L["valor_bruto"], "erro": L["erro"], "obs": o.get("obs", L["obs"]), "avisos": [], "pendente": False}
        conta = _por_nome(contas, L["conta_nome"]) if L["conta_nome"] else None
        it["conta_id"] = conta["id"] if conta else pend["conta_padrao"]
        if L["conta_nome"] and not conta:
            it["avisos"].append(f"conta \"{L['conta_nome']}\" não encontrada: usei a conta padrão")
        it["tipo_auto"] = xi.tipo_inicial(L) if not L["erro"] else "despesa"
        if it["tipo_auto"] in ("receita", "despesa") and xi.dica_conta_propria(L["descricao"], nomes_espaco):
            it["tipo_auto"] = "transferencia"  # parece transferência da própria família: vai para "a decidir", nunca vira receita sozinha
        it["tipo"] = o.get("tipo") or it["tipo_auto"]
        # vínculo: conta destino (c:ID) ou cartão (k:ID)
        vinc = o.get("vinc")
        if vinc is None:
            dest = _por_nome(contas, L["destino_nome"]) if L["destino_nome"] else None
            cart = _por_nome(cartoes, L["cartao_nome"]) if L["cartao_nome"] else None
            if not cart and it["tipo"] in ("pagamento_fatura", "compra_cartao"):
                cart = next((c for c in cartoes if xi.norm(c["nome"]) and xi.norm(c["nome"]) in xi.norm(L["descricao"])), None) or (cartoes[0] if len(cartoes) == 1 else None)
            vinc = f"k:{cart['id']}" if cart and it["tipo"] in ("pagamento_fatura", "compra_cartao") else (f"c:{dest['id']}" if dest else "")
        it["vinc"] = vinc
        # categoria
        cat_id, origem = None, None
        if "categoria" in o and o["categoria"] != "":
            cat_id, origem = _id(o["categoria"]), "editada"
        elif L["categoria_nome"] and _por_nome(cats, L["categoria_nome"]):
            cat_id, origem = _por_nome(cats, L["categoria_nome"])["id"], "arquivo"
        else:
            regra = cartao_analise.regra_para(regras, L["descricao"])
            if regra and regra.get("categoria_id"):
                cat_id, origem = regra["categoria_id"], "aprendida"
            else:
                nome_sug = categorias_cartao.sugerir_categoria(L["descricao"])
                sug = _por_nome(cats, nome_sug) if nome_sug else None
                cat_id = sug["id"] if sug else (db.sugerir_categoria_por_descricao(org_id, L["descricao"]) or None)
                origem = "sugerida" if cat_id else None
        tipo_cat = "receita" if (it["valor"] or 0) > 0 and it["tipo"] == "receita" else "despesa"
        if not cat_id:
            fallback = outros["receita" if it["tipo"] == "receita" else "despesa"]
            cat_id, origem = (fallback["id"] if fallback else None), "pendente"
            it["pendente"] = True
        it["categoria"], it["cat_origem"] = cat_id, origem
        # forma
        forma = _id(o.get("forma")) if "forma" in o else None
        if forma is None:
            f_arq = _por_nome(formas, L["forma_nome"]) if L["forma_nome"] else None
            forma = f_arq["id"] if f_arq else (forma_cartao["id"] if it["tipo"] == "compra_cartao" and forma_cartao else pend["forma_padrao"])
        it["forma"] = forma
        itens.append(it)

    # ---- pares de transferência entre as linhas do arquivo (só as que têm conta própria definida)
    base = [{"idx": i, "conta_id": it["conta_id"], "data": it["data"], "valor": it["valor"], "tipo": it["tipo"], "descricao": it["descricao"]}
            for i, it in enumerate(itens) if not it["erro"] and it["valor"] is not None and it["data"] and it["tipo"] in ("receita", "despesa", "transferencia")
            and pend["over"].get(it["n"], {}).get("tipo") in (None, "transferencia")]
    for sai, ent in xi.casar_transferencias(base):
        itens[sai]["tipo"], itens[sai]["vinc"], itens[sai]["par_com"] = "transferencia", f"c:{itens[ent]['conta_id']}", itens[ent]["n"]
        itens[ent]["tipo"], itens[ent]["ponta"] = "transferencia", itens[sai]["n"]
        itens[sai]["avisos"].append(f"casada com a linha {itens[ent]['n']} (entrada na outra conta)")
        itens[ent]["avisos"].append(f"ponta de entrada da transferência da linha {itens[sai]['n']}: não cria outro lançamento")
        itens[sai]["pendente"] = itens[ent]["pendente"] = False
    for it in itens:
        if it["tipo"] == "pagamento_fatura" or (it["tipo"] == "transferencia"):
            it["pendente"] = False

    # ---- transferência sem a outra conta no sistema: NÃO vira receita/despesa sozinha. Fica "a decidir" até a pessoa escolher.
    contas_ids = {c["id"] for c in contas}
    for it in itens:
        it["a_decidir"], it["decisao"], it["divisao"] = False, None, None
        if it["erro"] or it["valor"] is None or not it["data"] or it.get("ponta") or it["tipo"] != "transferencia":
            continue
        dest = _id(it["vinc"][2:]) if it["vinc"].startswith("c:") else None
        if dest in contas_ids and dest != it["conta_id"]:
            continue
        it["a_decidir"] = True
        o = pend["over"].get(it["n"], {})
        dec, contra = o.get("dec"), _id(o.get("contra"))
        valor_abs = round(abs(it["valor"]), 2)
        if dec == "interna" and contra in contas_ids and contra != it["conta_id"]:
            it["vinc"], it["decisao"] = f"c:{contra}", "interna"
        elif dec in ("receita", "despesa") and (dec == "receita") == (it["valor"] > 0):
            it["tipo"], it["decisao"] = dec, dec
            cat = _id(o.get("catdec"))
            fb = outros[dec]
            it["categoria"], it["cat_origem"], it["pendente"] = (cat, "editada", False) if cat else (fb["id"] if fb else None, "pendente", True)
            parte = xi.parse_valor(o.get("parte")) if dec == "receita" and (o.get("parte") or "").strip() else None
            if parte and 0 < parte < valor_abs:
                it["divisao"] = {"p1": round(parte, 2), "p2": round(valor_abs - parte, 2)}
    # ---- duplicidades
    datas = [it["data"] for it in itens if it["data"]]
    existentes, transf_ex, pag_ex, cartao_ex, transf_rows = {}, set(), set(), [], []
    if datas:
        ini, fim = min(datas) - timedelta(days=6), max(datas) + timedelta(days=6)
        for r in db.query_all("""SELECT conta_bancaria_id, data, valor, descricao FROM lancamentos WHERE organizacao_id = %s AND conta_bancaria_id IS NOT NULL AND data BETWEEN %s AND %s""", (org_id, ini, fim)):
            k = xi.chave_duplicidade(r["conta_bancaria_id"], r["data"], r["valor"], r["descricao"])
            existentes[k] = existentes.get(k, 0) + 1
        transf_rows = db.query_all("SELECT conta_origem_id, conta_destino_id, valor, data FROM transferencias_contas WHERE organizacao_id = %s AND data BETWEEN %s AND %s", (org_id, ini, fim))
        for r in transf_rows:
            transf_ex.add((r["conta_origem_id"], r["conta_destino_id"], round(float(r["valor"]), 2), r["data"]))
        for r in db.query_all("SELECT conta_bancaria_id, valor, data FROM pagamentos_fatura WHERE organizacao_id = %s AND data BETWEEN %s AND %s", (org_id, ini, fim)):
            pag_ex.add((r["conta_bancaria_id"], round(float(r["valor"]), 2), r["data"]))
        for r in db.query_all("""SELECT l.cartao_id, l.data, l.valor, l.descricao, NULL AS fonte FROM lancamentos l WHERE l.organizacao_id = %s AND l.cartao_id IS NOT NULL AND l.data BETWEEN %s AND %s""", (org_id, ini, fim)):
            cartao_ex.append((r["cartao_id"], r["data"], round(float(r["valor"]), 2), r["descricao"] or ""))
        for r in db.query_all("""SELECT f.cartao_id, lc.data_iso, lc.valor, COALESCE(lc.fornecedor, lc.descricao) AS descricao FROM lancamentos_cartao lc JOIN faturas f ON f.id = lc.fatura_id
                                 JOIN cartoes c ON c.id = f.cartao_id WHERE c.organizacao_id = %s AND lc.sinal = 'D' AND lc.data_iso BETWEEN %s AND %s""", (org_id, ini, fim)):
            cartao_ex.append((r["cartao_id"], r["data_iso"], round(float(r["valor"]), 2), r["descricao"] or ""))
    chaves = [(i, xi.chave_duplicidade(it["conta_id"], it["data"], it["valor"], it["descricao"])) for i, it in enumerate(itens)
              if it["tipo"] in ("receita", "despesa") and not it["erro"] and it["data"] and it["valor"] is not None]
    dup = xi.marcar_duplicadas(chaves, existentes)
    for i, it in enumerate(itens):
        it["dup"] = None
        if it["erro"] or it["valor"] is None or not it["data"]:
            continue
        v = round(abs(it["valor"]), 2)
        if i in dup:
            it["dup"] = "já existe um lançamento igual nesta conta (mesma data, valor e descrição)"
        elif it["tipo"] == "transferencia" and not it.get("ponta") and it["vinc"].startswith("c:"):
            d_ = _id(it["vinc"][2:])
            if (it["conta_id"], d_, v, it["data"]) in transf_ex or (d_, it["conta_id"], v, it["data"]) in transf_ex:
                it["dup"] = "já existe uma transferência igual entre estas contas"
        elif it["tipo"] == "compra_cartao" and it["vinc"].startswith("k:"):
            cid = _id(it["vinc"][2:])
            if any(c == cid and abs((d - it["data"]).days) <= 5 and val == v and cf.parecidas(dsc, it["descricao"]) for c, d, val, dsc in cartao_ex if d):
                it["dup"] = "esta compra já está lançada ou já consta numa fatura importada deste cartão"
        if it["tipo"] == "compra_cartao" and not it["vinc"].startswith("k:"):
            it["avisos"].append("escolha o cartão desta compra")
    for it in itens:
        if it.get("a_decidir") and not it["dup"] and not it["erro"]:
            v = round(abs(it["valor"]), 2)
            if any(v == round(float(r["valor"]), 2) and it["data"] == r["data"] and it["conta_id"] in (r["conta_origem_id"], r["conta_destino_id"]) for r in transf_rows):
                it["dup"] = "já existe uma transferência igual envolvendo esta conta"
                continue
            mesmos = [round(float(r["valor"]), 2) for r in db.query_all(
                """SELECT valor, descricao FROM lancamentos WHERE organizacao_id = %s AND conta_bancaria_id = %s AND data = %s""", (org_id, it["conta_id"], it["data"]))
                if xi.norm_desc(r["descricao"] or "").startswith(xi.norm_desc(it["descricao"] or "")[:25])]
            if v in mesmos or (len(mesmos) >= 2 and abs(sum(mesmos) - v) < 0.005):
                it["dup"] = "esta linha já foi importada (como lançamento único ou dividido)"
    # ---- incluir? (padrão: tudo que não é duplicata, erro ou ponta de entrada)
    for it in itens:
        padrao = not (it["erro"] or it["dup"] or it.get("ponta"))
        it["incluir"] = padrao if "inc" not in pend["over"].get(it["n"], {}) else bool(pend["over"][it["n"]]["inc"])
        if it.get("ponta"):
            it["incluir"] = False
        if it.get("a_decidir"):
            # a escolha da pessoa é o que manda: sem decisão a linha não entra (fica pendente); decidida, entra (salvo duplicata)
            it["incluir"] = bool(it["decisao"]) and not it["dup"]
        if it["tipo"] == "compra_cartao" and not it["vinc"].startswith("k:"):
            it["incluir"] = False if "inc" not in pend["over"].get(it["n"], {}) else it["incluir"]
    _pagamentos(itens, pend, org_id, {c["id"]: c for c in cartoes})
    return itens, {"contas": contas, "cartoes": cartoes, "cats": cats, "formas": formas}


def _pagamentos(itens, pend, org_id, cartoes):
    """Cada pagamento de fatura só baixa a fatura do MESMO cartão e da competência certa (vencimento perto da data do pagamento).
    Sem fatura correspondente: a linha vem desmarcada e em vermelho; marcá-la registra um pagamento histórico daquela competência.
    Acima do total em aberto: bloqueado, a menos que a pessoa confirme o crédito. Pagamento já registrado: bloqueado (não duplica)."""
    pags = [it for it in itens if it["tipo"] == "pagamento_fatura" and not it["erro"] and it["data"] and it["valor"] is not None]
    if not pags:
        return
    fats = cartao_fatura_db.faturas(org_id)
    falta = {(f["cartao_id"], f["mes"]): f["falta"] for f in fats}
    ex = {}
    for r in db.query_all("SELECT cartao_id, mes_referencia, conta_bancaria_id, valor, data FROM pagamentos_fatura WHERE organizacao_id = %s", (org_id,)):
        k = (r["cartao_id"], r["mes_referencia"], r["conta_bancaria_id"], round(float(r["valor"]), 2), r["data"])
        ex[k] = ex.get(k, 0) + 1
    for it in sorted(pags, key=lambda i: (i["data"], i["n"])):
        o = pend["over"].get(it["n"], {})
        v = round(abs(it["valor"]), 2)
        cid = _id(it["vinc"][2:]) if it["vinc"].startswith("k:") else None
        if cid not in cartoes:
            it["pf"] = {"status": "sem_cartao"}
            it["avisos"].append("escolha o cartão deste pagamento de fatura")
            it["incluir"] = False
            continue
        c = cartoes[cid]
        comp = o.get("comp") if re.fullmatch(r"\d{4}-(0[1-9]|1[0-2])", o.get("comp") or "") else None
        if comp:
            f = next((x for x in fats if x["cartao_id"] == cid and x["mes"] == comp), None)
        else:
            f = cf.fatura_do_pagamento([x for x in fats if x["cartao_id"] == cid], it["data"])
            comp = f["mes"] if f else cf.competencia_do_pagamento(it["data"], c.get("dia_vencimento"))
        pf = {"status": "ok", "cartao": c["nome"], "mes": comp, "rotulo": rotulo_mes(comp), "tem_fatura": bool(f), "valor": v, "total": None, "falta_antes": None, "restante": None}
        it["bloqueado"] = None
        if f:
            fa = falta.get((cid, comp), 0.0)
            pf.update(total=f["total"], falta_antes=round(fa, 2), restante=round(fa - v, 2))
            if v > fa + 0.004:
                pf["status"] = "excede"
                if o.get("cred"):
                    it["incluir"] = True  # a pessoa confirmou o crédito: vale como escolha de importar esta linha
                else:
                    it["bloqueado"] = f"o pagamento ({_brl(v)}) é maior do que falta pagar na fatura de {pf['rotulo']} ({_brl(max(fa, 0))}). Confirme o crédito/saldo a favor para liberar"
        else:
            pf["status"] = "sem_fatura"
            if "inc" not in o:
                it["incluir"] = False
        chave = (cid, comp, it["conta_id"], v, it["data"])
        if ex.get(chave):
            ex[chave] -= 1
            it["dup"] = "este pagamento de fatura (mesmo cartão, competência, conta, data e valor) já está registrado"
            it["bloqueado"] = it["bloqueado"] or "pagamento já registrado: não grava de novo"
        if it["bloqueado"]:
            it["incluir"] = False
        elif f and it["incluir"]:
            falta[(cid, comp)] = fa - v
        it["pf"] = pf
        if it["incluir"] is False and not it["dup"] and not it["bloqueado"] and pf["status"] == "sem_fatura":
            it["avisos"].append(f"não há fatura de {pf['rotulo']} deste cartão no sistema: marque a linha para registrar como pagamento de fatura (histórico) ou importe antes o PDF dessa fatura")


def _plano(itens, ctx):
    """A classificação FINAL de cada linha. Prévia (totais na tela) e confirmação (gravação) usam EXATAMENTE esta lista:
    nenhuma outra parte do código decide a natureza de uma linha. Devolve (ops, fora)."""
    contas_ok = {c["id"] for c in ctx["contas"]}
    cartoes = {c["id"]: c for c in ctx["cartoes"]}
    cats_ok = {c["id"]: c for c in ctx["cats"]}
    formas_ok = {f["id"] for f in ctx["formas"]}
    outras_rec = next((c["id"] for c in ctx["cats"] if xi.norm(c["nome"]) == "outras receitas"), None) or next((c["id"] for c in ctx["cats"] if xi.norm(c["nome"]) == "outros"), None)
    ops, fora = [], []
    for it in itens:
        if it.get("a_decidir") and not it["decisao"]:
            fora.append({"n": it["n"], "motivo": "a_decidir", "item": it})
            continue
        if not it["incluir"] or it["erro"] or it.get("ponta") or it.get("bloqueado"):
            fora.append({"n": it["n"], "motivo": "bloqueado" if it.get("bloqueado") else "fora", "item": it})
            continue
        if it["conta_id"] not in contas_ok:
            fora.append({"n": it["n"], "motivo": "conta", "item": it})
            continue
        v, tipo, desc = round(abs(it["valor"]), 2), it["tipo"], (it["descricao"] or "")[:500]
        cat = it["categoria"] if it["categoria"] in cats_ok else None
        forma = it["forma"] if it["forma"] in formas_ok else None
        base = {"n": it["n"], "data": it["data"], "desc": desc, "conta_id": it["conta_id"], "forma": forma, "obs": it["obs"] or None}
        if tipo == "transferencia":
            dest = _id(it["vinc"][2:]) if it["vinc"].startswith("c:") else None
            if not dest or dest not in contas_ok or dest == it["conta_id"]:
                fora.append({"n": it["n"], "motivo": "a_decidir", "item": it})
                continue
            origem, destino = (it["conta_id"], dest) if (it["valor"] or 0) < 0 or it.get("par_com") else (dest, it["conta_id"])
            ops.append({**base, "kind": "transferencia", "valor": v, "origem": origem, "destino": destino})
        elif tipo == "pagamento_fatura":
            cid = _id(it["vinc"][2:]) if it["vinc"].startswith("k:") else None
            pf = it.get("pf") or {}
            if cid not in cartoes or not pf.get("mes"):
                fora.append({"n": it["n"], "motivo": "cartao", "item": it})
                continue
            d2 = desc if pf.get("tem_fatura") else (f"Pagamento de fatura (histórico) — competência {pf['rotulo']}" + (f": {desc}" if desc else ""))[:500]
            ops.append({**base, "kind": "pagamento_fatura", "valor": v, "cartao_id": cid, "mes": pf["mes"], "desc": d2})
        elif tipo == "compra_cartao":
            cid = _id(it["vinc"][2:]) if it["vinc"].startswith("k:") else None
            c = cartoes.get(cid)
            if not c:
                fora.append({"n": it["n"], "motivo": "cartao", "item": it})
                continue
            ops.append({**base, "kind": "compra_cartao", "valor": v, "cartao_id": cid, "cat": cat, "mes": cf.mes_da_fatura(it["data"], c.get("dia_fechamento"), c.get("dia_vencimento")),
                        "aprender": (desc, cat) if it["cat_origem"] == "editada" and cat and not it["pendente"] else None})
        elif tipo in ("receita", "despesa"):
            aprender = (desc, cat) if it["cat_origem"] == "editada" and cat and not it["pendente"] else None
            if it.get("divisao") and tipo == "receita":
                d = it["divisao"]
                ops.append({**base, "kind": "receita", "valor": d["p1"], "cat": cat, "aprender": aprender, "parte": "recorrente"})
                ops.append({**base, "kind": "receita", "valor": d["p2"], "cat": outras_rec, "desc": (desc + " — excedente não recorrente")[:500],
                            "obs": "receita não recorrente", "aprender": None, "parte": "nao_recorrente"})
            else:
                ops.append({**base, "kind": tipo, "valor": v, "cat": cat, "aprender": aprender})
        else:
            fora.append({"n": it["n"], "motivo": "tipo", "item": it})
    return ops, fora


KINDS = ("receita", "despesa", "transferencia", "pagamento_fatura", "compra_cartao")


def _totais(ops):
    """{tipo: [linhas do arquivo, lançamentos gravados, soma]}. É isso que a prévia mostra e a confirmação tem de gravar."""
    t = {k: [0, 0, 0.0] for k in KINDS}
    vistos = set()
    for o in ops:
        t[o["kind"]][1] += 1
        t[o["kind"]][2] = round(t[o["kind"]][2] + o["valor"], 2)
        if (o["kind"], o["n"]) not in vistos:
            vistos.add((o["kind"], o["n"]))
            t[o["kind"]][0] += 1
    return t


def _esperado(ops, fora, ajustes=None, risco=None):
    return json.dumps({"tot": _totais(ops), "pendentes": sorted(f["n"] for f in fora if f["motivo"] == "a_decidir"),
                       "ajustes": {str(k): round(v, 2) for k, v in sorted((ajustes or {}).items())}, "risco": sorted(risco or [])}, sort_keys=True)


def _resumo(itens, ctx, pend, org_id, ops, fora):
    cats = {c["id"]: c["nome"] for c in ctx["cats"]}
    por_n = {it["n"]: it for it in itens}
    tot = _totais(ops)
    por_cat, mov, n_dup, n_pend, n_erro = {}, {}, 0, 0, 0
    for it in itens:
        if it["erro"]:
            n_erro += 1
        if it["dup"]:
            n_dup += 1
    for o in ops:
        v, c = o["valor"], o["conta_id"]
        if por_n[o["n"]]["pendente"] and o.get("parte") != "nao_recorrente":
            n_pend += 1
        if o["kind"] in ("receita", "despesa", "compra_cartao"):
            k = (("receita" if o["kind"] == "receita" else "despesa"), cats.get(o["cat"], "Sem categoria"))
            por_cat[k] = por_cat.get(k, 0) + v
        if o["kind"] == "receita":
            mov[c] = mov.get(c, 0) + v
        elif o["kind"] in ("despesa", "pagamento_fatura"):
            mov[c] = mov.get(c, 0) - v
        elif o["kind"] == "transferencia":
            mov[o["origem"]] = mov.get(o["origem"], 0) - v
            mov[o["destino"]] = mov.get(o["destino"], 0) + v
    nomes_contas = {c["id"]: c["nome"] for c in ctx["contas"]}
    contas_por_id = {c["id"]: c for c in ctx["contas"]}
    arq = pend.get("saldo_arq")
    finais = {int(k): v for k, v in (pend.get("saldos_conta") or {}).items()}
    if arq and pend["conta_padrao"] not in finais:
        finais[pend["conta_padrao"]] = arq["valor"]
    # primeira data importada em cada conta (para saber se há lançamento já existente a partir dela)
    primeira = {}
    for o in ops:
        for cid in ((o["origem"], o["destino"]) if o["kind"] == "transferencia" else (o["conta_id"],)):
            primeira[cid] = min(primeira.get(cid, o["data"]), o["data"])
    ajustes_pedidos = {int(k): v for k, v in (pend.get("ajustes") or {}).items()}
    saldos, ajustes, risco = [], {}, []
    for cid in sorted(set(mov) | set(finais) | set(ajustes_pedidos)):
        if cid not in contas_por_id:
            continue
        delta = round(mov.get(cid, 0.0), 2)
        inicial = float(contas_por_id[cid]["saldo_inicial"] or 0)
        antes = db.saldo_atual_conta(cid, org_id) or 0.0
        depois = round(antes + delta, 2)
        final = finais.get(cid)
        dif = round(final - depois, 2) if final is not None else None
        d0 = primeira.get(cid)
        n_exist = 0
        if d0:
            n_exist = int(db.query_one("""SELECT (SELECT count(*) FROM lancamentos WHERE organizacao_id = %(o)s AND conta_bancaria_id = %(c)s AND fatura_mes IS NULL AND data >= %(d)s)
                                            + (SELECT count(*) FROM transferencias_contas WHERE organizacao_id = %(o)s AND (conta_origem_id = %(c)s OR conta_destino_id = %(c)s) AND data >= %(d)s)
                                            + (SELECT count(*) FROM pagamentos_fatura WHERE organizacao_id = %(o)s AND conta_bancaria_id = %(c)s AND data >= %(d)s) AS n""",
                                         {"o": org_id, "c": cid, "d": d0})["n"])
        nao_fecha = dif is not None and abs(dif) > 0.004
        sobrepoe = n_exist > 0 and abs(inicial) > 0.004
        alerta = nao_fecha or sobrepoe
        sugerido = round(final - (antes - inicial + delta), 2) if final is not None else None  # abertura = saldo final − (movimento já existente + movimento importado)
        novo = ajustes_pedidos.get(cid)
        if novo is not None:
            ajustes[cid] = round(novo, 2)
        elif alerta and delta != 0:
            risco.append(cid)
        saldos.append({"conta": nomes_contas.get(cid, "?"), "id": cid, "inicial": inicial, "antes": antes, "delta": delta, "depois": depois, "final": final, "dif": dif,
                       "n_exist": n_exist, "primeira": d0, "nao_fecha": nao_fecha, "sobrepoe": sobrepoe, "alerta": alerta, "sugerido": sugerido,
                       "ajuste": ajustes.get(cid), "depois_ajustado": round(depois + (ajustes[cid] - inicial), 2) if cid in ajustes else None,
                       "em_risco": cid in risco})
    ref = None
    if arq:
        s = next((x for x in saldos if x["id"] == pend["conta_padrao"]), None)
        depois = s["depois"] if s else (db.saldo_atual_conta(pend["conta_padrao"], org_id) or 0.0)
        atual_inicial = float(contas_por_id[pend["conta_padrao"]]["saldo_inicial"] or 0)
        dif = round(arq["valor"] - depois, 2)
        ref = {"informado": arq["valor"], "data": arq["data"], "origem": arq["origem"], "calculado": depois, "dif": dif, "bate": abs(dif) < 0.005,
               "saldo_inicial_sugerido": round(atual_inicial + dif, 2), "conta": nomes_contas.get(pend["conta_padrao"])}
    return {"tot": tot, "por_cat": sorted(((k[0], k[1], v) for k, v in por_cat.items()), key=lambda x: (x[0], -x[2])), "saldos": saldos, "ref": ref,
            "ajustes": ajustes, "risco": [s for s in saldos if s["em_risco"]],
            "n_dup": n_dup, "n_pend": n_pend, "n_erro": n_erro, "n_incluir": len({o["n"] for o in ops}), "n_total": len(itens),
            "decidir": [f["item"] for f in fora if f["motivo"] == "a_decidir"], "decidir_soma": round(sum(abs(f["item"]["valor"]) for f in fora if f["motivo"] == "a_decidir"), 2),
            "esperado": _esperado(ops, fora, ajustes, [s["id"] for s in saldos if s["em_risco"]])}


def _aplicar_form(pend, form):
    """Guarda no pendente o que a pessoa mexeu na prévia (nada vai para o banco)."""
    if pend["formato"] == "csv" and form.get("mapa_enviado"):
        mapa = {c: int(form[f"mapa_{c}"]) for c in xi.CAMPOS + ["credito", "debito"] if (form.get(f"mapa_{c}") or "").isdigit()}
        pend["mapa"] = mapa
        pend["linhas"] = xi.linhas_do_csv(pend["dados"], mapa)
        pend["over"] = {}
    if _id(form.get("conta_padrao")):
        pend["conta_padrao"] = _id(form["conta_padrao"])
    if form.get("saldo_final") is not None and form.get("editou_saldo"):
        v = xi.parse_valor(form.get("saldo_final"))
        pend["saldo_arq"] = {"valor": v, "data": xi.parse_data(form.get("saldo_data")), "origem": "informado por você"} if v is not None else None
    # saldo final por conta e ajuste do saldo inicial (nada é gravado: só vira escolha da pessoa até confirmar)
    for k in list(form.keys()):
        if k.startswith("cv_") and k[3:].isdigit():
            cid = int(k[3:])
            v = xi.parse_valor(form.get(f"sf_{cid}")) if (form.get(f"sf_{cid}") or "").strip() else None
            pend.setdefault("saldos_conta", {})
            if v is None:
                pend["saldos_conta"].pop(cid, None)
            else:
                pend["saldos_conta"][cid] = v
            pend.setdefault("ajustes", {})
            nv = xi.parse_valor(form.get(f"ajv_{cid}")) if (form.get(f"ajv_{cid}") or "").strip() else None
            if form.get(f"aj_{cid}") == "on" and nv is not None:
                pend["ajustes"][cid] = nv
            else:
                pend["ajustes"].pop(cid, None)
    if not form.get("linhas_enviadas"):
        return
    for L in pend["linhas"]:
        n = L["n"]
        if f"vis_{n}" not in form:
            continue
        o = pend["over"].setdefault(n, {})
        o["inc"] = form.get(f"inc_{n}") == "on"
        orig = (form.get(f"orig_{n}") or "§§§").split("§")
        orig = (orig + ["", "", "", ""])[:4]
        for pos, campo, chave in ((0, "tipo", "tipo"), (1, "cat", "categoria"), (2, "forma", "forma"), (3, "vinc", "vinc")):
            novo_v = form.get(f"{campo}_{n}")
            if novo_v is not None and novo_v != orig[pos]:  # só vira edição o que a pessoa mudou em relação ao que a tela mostrava
                o[chave] = novo_v
        if form.get(f"comp_{n}") is not None and form.get(f"comp_{n}") != form.get(f"compo_{n}"):
            o["comp"] = (form.get(f"comp_{n}") or "").strip()
        o["cred"] = form.get(f"cred_{n}") == "on"
        for campo, chave in (("dec", "dec"), ("contra", "contra"), ("catdec", "catdec"), ("parte", "parte")):
            if form.get(f"{campo}_{n}") is not None:
                o[chave] = form.get(f"{campo}_{n}")
        if form.get(f"obs_{n}") is not None and form.get(f"obs_{n}") != (L["obs"] or "") or "obs" in o:
            o["obs"] = form.get(f"obs_{n}", "")


# ---------- prévia ----------

def _efeitos(it, tot, ctx):
    """O que cada escolha faz nos totais, para a pessoa ver ANTES de decidir (os totais atuais não incluem esta linha)."""
    v = round(abs(it["valor"]), 2)
    r = tot["receita"]
    out = {"interna": f"Transferência interna: receitas ficam em {r[0]} linha(s) / {_brl(r[2])} (sem esta linha); +1 transferência de {_brl(v)}, que não conta como receita nem gasto."}
    if it["valor"] > 0:
        out["receita"] = f"Receita: receitas passam para {r[0] + 1} linha(s) / {_brl(r[2] + v)}. Com divisão, são 2 lançamentos (recorrente + excedente não recorrente)."
    else:
        d = tot["despesa"]
        out["despesa"] = f"Despesa: despesas passam para {d[0] + 1} linha(s) / {_brl(d[2] + v)}."
    out["nada"] = "Deixar de fora: nada muda nos totais; a linha continua pendente."
    return out


def _render_previa(token, pend):
    org_id = g.usuario_atual["organizacao_id"]
    itens, ctx = _resolver(pend, org_id)
    ops, fora = _plano(itens, ctx)
    resumo = _resumo(itens, ctx, pend, org_id, ops, fora)
    for it in itens:
        if it.get("a_decidir"):
            it["efeitos"] = _efeitos(it, resumo["tot"], ctx)
    return render_template("extrato_importar_previa.html", token=token, pend=pend, itens=itens, ctx=ctx, resumo=resumo, tipos=TIPOS, brl=_brl, campos=xi.CAMPOS, rotulos=xi.ROTULOS,
                           colunas=pend.get("dados", {}).get("colunas", []), mapa=pend.get("mapa", {}), cats_receita=[c for c in ctx["cats"] if c["tipo"] in ("receita", "ambos")],
                           cats_despesa=[c for c in ctx["cats"] if c["tipo"] in ("despesa", "ambos")])


@impext_bp.route("/previa/<token>", methods=["GET", "POST"])
@login_required
@requer_organizacao
def previa(token):
    request.max_form_parts = 100000
    pend = _pend(token)
    if not pend:
        flash("A prévia expirou: envie o arquivo de novo.", "erro")
        return redirect(url_for("impext.upload"))
    if request.method == "POST":
        _aplicar_form(pend, request.form)
    return _render_previa(token, pend)


# ---------- confirmar ----------

@impext_bp.route("/confirmar/<token>", methods=["POST"])
@login_required
@requer_organizacao
def confirmar(token):
    request.max_form_parts = 100000
    org_id, uid = g.usuario_atual["organizacao_id"], g.usuario_atual["id"]
    pend = _pend(token)
    if not pend:
        flash("A prévia expirou: envie o arquivo de novo.", "erro")
        return redirect(url_for("impext.upload"))
    _aplicar_form(pend, request.form)
    itens, ctx = _resolver(pend, org_id)
    ops, fora = _plano(itens, ctx)
    # TRAVA prévia = confirmação: os totais que a pessoa viu (contagem e soma por tipo) têm de ser exatamente o que vai ser gravado
    resumo = _resumo(itens, ctx, pend, org_id, ops, fora)
    agora = resumo["esperado"]
    visto = request.form.get("esperado") or ""
    if visto != agora:
        return render_template("extrato_importar_divergencia.html", token=token, visto=_ler_esperado(visto), agora=_ler_esperado(agora), rotulos=ROT_KINDS, brl=_brl), 409
    if resumo["risco"] and request.form.get("risco") != "on":
        nomes = ", ".join(s["conta"] for s in resumo["risco"])
        flash(f"Não gravei nada: o saldo inicial de {nomes} pode duplicar o saldo. Ajuste o saldo inicial na tabela ou marque “Entendo o risco de duplicar o saldo”.", "erro")
        return redirect(url_for("impext.previa", token=token))
    cartoes = {c["id"]: c for c in ctx["cartoes"]}
    contas_ok = {c["id"] for c in ctx["contas"]}
    conn = db.get_conn()
    gravado = {k: [0, 0, 0.0] for k in KINDS}
    vistos = set()
    afetadas, aprender = set(), []
    try:
        with conn.cursor() as cur:
            for o in ops:
                k = o["kind"]
                if k == "transferencia":
                    cur.execute("""INSERT INTO transferencias_contas (organizacao_id, conta_origem_id, conta_destino_id, valor, data, descricao, criado_por)
                                   VALUES (%s, %s, %s, %s, %s, %s, %s)""", (org_id, o["origem"], o["destino"], o["valor"], o["data"], o["desc"], uid))
                elif k == "pagamento_fatura":
                    cur.execute("""INSERT INTO pagamentos_fatura (organizacao_id, cartao_id, mes_referencia, conta_bancaria_id, valor, data, descricao, criado_por)
                                   VALUES (%s, %s, %s, %s, %s, %s, %s, %s)""", (org_id, o["cartao_id"], o["mes"], o["conta_id"], o["valor"], o["data"], o["desc"], uid))
                elif k == "compra_cartao":
                    cur.execute("""INSERT INTO lancamentos (organizacao_id, data, tipo, valor, descricao, categoria_id, forma_pagamento_id, cartao_id, observacao, fatura_mes, criado_por, criado_em)
                                   VALUES (%s, %s, 'despesa', %s, %s, %s, %s, %s, %s, %s, %s, now())""", (org_id, o["data"], o["valor"], o["desc"], o["cat"], o["forma"], o["cartao_id"], o["obs"], o["mes"], uid))
                    afetadas.add((o["cartao_id"], o["mes"]))
                else:
                    cur.execute("""INSERT INTO lancamentos (organizacao_id, data, tipo, valor, descricao, categoria_id, forma_pagamento_id, conta_bancaria_id, observacao, criado_por, criado_em)
                                   VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, now())""", (org_id, o["data"], k, o["valor"], o["desc"], o["cat"], o["forma"], o["conta_id"], o["obs"], uid))
                gravado[k][1] += 1
                gravado[k][2] = round(gravado[k][2] + o["valor"], 2)
                if (k, o["n"]) not in vistos:
                    vistos.add((k, o["n"]))
                    gravado[k][0] += 1
                if o.get("aprender"):
                    aprender.append(o["aprender"])
            # ajuste do saldo inicial: só o campo saldo_inicial da conta (não é receita, despesa nem transferência; nada é apagado)
            for cid, novo in resumo["ajustes"].items():
                if cid not in contas_ok:
                    raise ValueError("conta inválida no ajuste")
                cur.execute("UPDATE contas_bancarias SET saldo_inicial = %s WHERE id = %s AND organizacao_id = %s", (novo, cid, org_id))
            # conferência final dentro da transação: o que foi gravado tem de ser igual ao que a prévia mostrou
            if json.dumps(gravado, sort_keys=True) != json.dumps(_totais(ops), sort_keys=True):
                raise ValueError("o gravado difere do que a prévia mostrou")
        conn.commit()
    except Exception:
        conn.rollback()
        flash("Não consegui salvar a importação, então nada foi gravado. Confira a prévia e tente de novo.", "erro")
        return redirect(url_for("impext.previa", token=token))
    # aprendizado: categorias escolhidas à mão viram regra para as próximas importações
    if request.form.get("aprender") == "on":
        for desc, cat in aprender:
            padrao = " ".join(xi.norm_desc(desc).upper().split()[:2])[:40]
            if len(padrao) >= 4:
                db.criar_regra_fornecedor(org_id, padrao, desc[:60], cat)
    # compras de cartão: se a fatura do mês já foi importada, reconhece e não duplica
    for cid, mes in afetadas:
        f = cartao_fatura_db.fatura_existente(org_id, cid, mes)
        if f:
            cartao_fatura_db.conciliar_importacao(org_id, cid, f["id"], mes)
    del _pendentes[token]
    partes = [f"{gravado[k][0]} {ROT_KINDS[k].lower()}" + (f" ({gravado[k][1]} lançamentos)" if gravado[k][1] != gravado[k][0] else "") for k in KINDS if gravado[k][0]]
    pend_dec = [f for f in fora if f["motivo"] == "a_decidir"]
    por_id = {s["id"]: s for s in resumo["saldos"]}
    aj_txt = "; ".join(f"{por_id[c]['conta']}: saldo inicial {_brl(por_id[c]['inicial'])} → {_brl(v)}" for c, v in resumo["ajustes"].items())
    risco_txt = ", ".join(s["conta"] for s in resumo["risco"])
    bloq = sum(1 for f in fora if f["motivo"] == "bloqueado")
    msg = "Importação concluída: " + ", ".join(partes) + (f". {len(fora)} linha(s) ficaram de fora" + (f" ({bloq} pagamento(s) de fatura bloqueado(s): acima do em aberto ou já registrado)" if bloq else "") if fora else "") + "."
    if aj_txt:
        msg += f" Saldo inicial ajustado (não é receita nem despesa): {aj_txt}."
    if risco_txt:
        msg += f" ⚠ Saldo inicial NÃO ajustado em {risco_txt}: você aceitou o risco de o saldo ficar duplicado."
    if pend_dec:
        msg += f" ⚠ {len(pend_dec)} transferência(s) sem decisão ficaram PENDENTES e não foram gravadas ({_brl(sum(abs(f['item']['valor']) for f in pend_dec))}): " + "; ".join(f"{f['item']['data'].strftime('%d/%m/%Y')} {f['item']['descricao'][:40]}" for f in pend_dec[:5]) + ". Importe de novo o arquivo para decidir."
    flash(msg, "aviso" if (pend_dec or risco_txt) else "sucesso")
    alertas.registrar_acao(org_id, g.usuario_atual, "extrato bancário importado", f"{pend['arquivo']} — {sum(v[1] for v in gravado.values())} lançamentos" + (f" · {aj_txt}" if aj_txt else "") + (f" · saldo inicial NÃO ajustado (risco aceito): {risco_txt}" if risco_txt else ""), url_for("lanc.extrato", todos=1))
    return redirect(url_for("lanc.extrato", todos=1))


ROT_KINDS = {"receita": "Receitas", "despesa": "Despesas", "transferencia": "Transferências", "pagamento_fatura": "Pagamentos de fatura", "compra_cartao": "Compras de cartão"}


def _ler_esperado(s):
    try:
        return json.loads(s)
    except Exception:
        return {"tot": {k: [0, 0, 0.0] for k in KINDS}, "pendentes": [], "invalido": True}

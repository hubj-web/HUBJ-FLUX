# -*- coding: utf-8 -*-
"""Importação de extrato bancário em lote (CSV e OFX), com prévia editável. Nada é gravado antes da confirmação."""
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
    itens = []
    for L in pend["linhas"]:
        o = pend["over"].get(L["n"], {})
        it = {"n": L["n"], "data": L["data"], "descricao": L["descricao"], "valor": L["valor_bruto"], "erro": L["erro"], "obs": o.get("obs", L["obs"]), "avisos": [], "pendente": False}
        conta = _por_nome(contas, L["conta_nome"]) if L["conta_nome"] else None
        it["conta_id"] = conta["id"] if conta else pend["conta_padrao"]
        if L["conta_nome"] and not conta:
            it["avisos"].append(f"conta \"{L['conta_nome']}\" não encontrada: usei a conta padrão")
        it["tipo_auto"] = xi.tipo_inicial(L) if not L["erro"] else "despesa"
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

    # ---- duplicidades
    datas = [it["data"] for it in itens if it["data"]]
    existentes, transf_ex, pag_ex, cartao_ex = {}, set(), set(), []
    if datas:
        ini, fim = min(datas) - timedelta(days=6), max(datas) + timedelta(days=6)
        for r in db.query_all("""SELECT conta_bancaria_id, data, valor, descricao FROM lancamentos WHERE organizacao_id = %s AND conta_bancaria_id IS NOT NULL AND data BETWEEN %s AND %s""", (org_id, ini, fim)):
            k = xi.chave_duplicidade(r["conta_bancaria_id"], r["data"], r["valor"], r["descricao"])
            existentes[k] = existentes.get(k, 0) + 1
        for r in db.query_all("SELECT conta_origem_id, conta_destino_id, valor, data FROM transferencias_contas WHERE organizacao_id = %s AND data BETWEEN %s AND %s", (org_id, ini, fim)):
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
            if (it["conta_id"], _id(it["vinc"][2:]), v, it["data"]) in transf_ex:
                it["dup"] = "já existe uma transferência igual entre estas contas"
        elif it["tipo"] == "compra_cartao" and it["vinc"].startswith("k:"):
            cid = _id(it["vinc"][2:])
            if any(c == cid and abs((d - it["data"]).days) <= 5 and val == v and cf.parecidas(dsc, it["descricao"]) for c, d, val, dsc in cartao_ex if d):
                it["dup"] = "esta compra já está lançada ou já consta numa fatura importada deste cartão"
        if it["tipo"] == "compra_cartao" and not it["vinc"].startswith("k:"):
            it["avisos"].append("escolha o cartão desta compra")
    # ---- incluir? (padrão: tudo que não é duplicata, erro ou ponta de entrada)
    for it in itens:
        padrao = not (it["erro"] or it["dup"] or it.get("ponta"))
        it["incluir"] = padrao if "inc" not in pend["over"].get(it["n"], {}) else bool(pend["over"][it["n"]]["inc"])
        if it.get("ponta"):
            it["incluir"] = False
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


def _resumo(itens, ctx, pend, org_id):
    cats = {c["id"]: c["nome"] for c in ctx["cats"]}
    tot = {"receita": [0, 0.0], "despesa": [0, 0.0], "transferencia": [0, 0.0], "pagamento_fatura": [0, 0.0], "compra_cartao": [0, 0.0]}
    por_cat, mov, n_dup, n_pend, n_erro = {}, {}, 0, 0, 0
    for it in itens:
        if it["erro"]:
            n_erro += 1
        if it["dup"]:
            n_dup += 1
        if not it["incluir"]:
            continue
        v = abs(it["valor"] or 0)
        tot[it["tipo"]][0] += 1
        tot[it["tipo"]][1] += v
        if it["pendente"]:
            n_pend += 1
        if it["tipo"] in ("receita", "despesa", "compra_cartao"):
            k = (("receita" if it["tipo"] == "receita" else "despesa"), cats.get(it["categoria"], "Sem categoria"))
            por_cat[k] = por_cat.get(k, 0) + v
        c = it["conta_id"]
        if it["tipo"] == "receita":
            mov[c] = mov.get(c, 0) + v
        elif it["tipo"] == "despesa" or it["tipo"] == "pagamento_fatura":
            mov[c] = mov.get(c, 0) - v
        elif it["tipo"] == "transferencia" and it["vinc"].startswith("c:"):
            mov[c] = mov.get(c, 0) - v
            d = _id(it["vinc"][2:])
            mov[d] = mov.get(d, 0) + v
    nomes_contas = {c["id"]: c["nome"] for c in ctx["contas"]}
    saldos = []
    for cid, delta in mov.items():
        antes = db.saldo_atual_conta(cid, org_id) or 0.0
        saldos.append({"conta": nomes_contas.get(cid, "?"), "antes": antes, "delta": round(delta, 2), "depois": round(antes + delta, 2), "id": cid})
    arq = pend.get("saldo_arq")
    ref = None
    if arq:
        s = next((x for x in saldos if x["id"] == pend["conta_padrao"]), None)
        depois = s["depois"] if s else (db.saldo_atual_conta(pend["conta_padrao"], org_id) or 0.0)
        atual_inicial = float(next(c["saldo_inicial"] for c in ctx["contas"] if c["id"] == pend["conta_padrao"]) or 0)
        dif = round(arq["valor"] - depois, 2)
        ref = {"informado": arq["valor"], "data": arq["data"], "origem": arq["origem"], "calculado": depois, "dif": dif, "bate": abs(dif) < 0.005,
               "saldo_inicial_sugerido": round(atual_inicial + dif, 2), "conta": nomes_contas.get(pend["conta_padrao"])}
    return {"tot": tot, "por_cat": sorted(((k[0], k[1], v) for k, v in por_cat.items()), key=lambda x: (x[0], -x[2])), "saldos": saldos, "ref": ref,
            "n_dup": n_dup, "n_pend": n_pend, "n_erro": n_erro, "n_incluir": sum(1 for i in itens if i["incluir"]), "n_total": len(itens)}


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
        if form.get(f"obs_{n}") is not None and form.get(f"obs_{n}") != (L["obs"] or "") or "obs" in o:
            o["obs"] = form.get(f"obs_{n}", "")


# ---------- prévia ----------

def _render_previa(token, pend):
    org_id = g.usuario_atual["organizacao_id"]
    itens, ctx = _resolver(pend, org_id)
    resumo = _resumo(itens, ctx, pend, org_id)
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
    contas_ok = {c["id"] for c in ctx["contas"]}
    cartoes = {c["id"]: c for c in ctx["cartoes"]}
    faturas = cartao_fatura_db.faturas(org_id)
    cats_ok = {c["id"] for c in ctx["cats"]}
    formas_ok = {f["id"] for f in ctx["formas"]}
    conn = db.get_conn()
    cont = {"receita": 0, "despesa": 0, "transferencia": 0, "pagamento_fatura": 0, "compra_cartao": 0, "ignoradas": 0}
    afetadas, aprender = set(), []
    try:
        with conn.cursor() as cur:
            for it in itens:
                if not it["incluir"] or it["erro"] or it.get("ponta") or it.get("bloqueado"):
                    cont["ignoradas"] += 1
                    if it.get("bloqueado"):
                        cont["bloqueadas"] = cont.get("bloqueadas", 0) + 1
                    continue
                v, tipo, desc = round(abs(it["valor"]), 2), it["tipo"], (it["descricao"] or "")[:500]
                cat = it["categoria"] if it["categoria"] in cats_ok else None
                forma = it["forma"] if it["forma"] in formas_ok else None
                if it["conta_id"] not in contas_ok:
                    raise ValueError("conta inválida")
                if tipo == "transferencia":
                    dest = _id(it["vinc"][2:]) if it["vinc"].startswith("c:") else None
                    if dest and dest in contas_ok and dest != it["conta_id"]:
                        origem, destino = (it["conta_id"], dest) if (it["valor"] or 0) < 0 or it.get("par_com") else (dest, it["conta_id"])
                        cur.execute("""INSERT INTO transferencias_contas (organizacao_id, conta_origem_id, conta_destino_id, valor, data, descricao, criado_por)
                                       VALUES (%s, %s, %s, %s, %s, %s, %s)""", (org_id, origem, destino, v, it["data"], desc, uid))
                        cont["transferencia"] += 1
                        continue
                    tipo = "receita" if (it["valor"] or 0) > 0 else "despesa"  # sem a outra conta: entra como movimento comum, pendente
                    cat = (next((c["id"] for c in ctx["cats"] if xi.norm(c["nome"]) in ("outros", "outras receitas") and (c["tipo"] in (tipo, "ambos"))), None))
                if tipo == "pagamento_fatura":
                    cid = _id(it["vinc"][2:]) if it["vinc"].startswith("k:") else None
                    pf = it.get("pf") or {}
                    if cid not in cartoes or not pf.get("mes"):
                        raise ValueError("pagamento de fatura sem cartão identificado")
                    mes = pf["mes"]
                    if not pf.get("tem_fatura"):
                        desc = (f"Pagamento de fatura (histórico) — competência {pf['rotulo']}" + (f": {desc}" if desc else ""))[:500]
                    if True:
                        cur.execute("""INSERT INTO pagamentos_fatura (organizacao_id, cartao_id, mes_referencia, conta_bancaria_id, valor, data, descricao, criado_por)
                                       VALUES (%s, %s, %s, %s, %s, %s, %s, %s)""", (org_id, cid, mes, it["conta_id"], v, it["data"], desc, uid))
                        cont["pagamento_fatura"] += 1
                        continue
                if tipo == "compra_cartao":
                    cid = _id(it["vinc"][2:]) if it["vinc"].startswith("k:") else None
                    c = cartoes.get(cid)
                    if not c:
                        cont["ignoradas"] += 1
                        continue
                    mes = cf.mes_da_fatura(it["data"], c.get("dia_fechamento"), c.get("dia_vencimento"))
                    cur.execute("""INSERT INTO lancamentos (organizacao_id, data, tipo, valor, descricao, categoria_id, forma_pagamento_id, cartao_id, observacao, fatura_mes, criado_por, criado_em)
                                   VALUES (%s, %s, 'despesa', %s, %s, %s, %s, %s, %s, %s, %s, now())""", (org_id, it["data"], v, desc, cat, forma, cid, it["obs"] or None, mes, uid))
                    cont["compra_cartao"] += 1
                    afetadas.add((cid, mes))
                    continue
                cur.execute("""INSERT INTO lancamentos (organizacao_id, data, tipo, valor, descricao, categoria_id, forma_pagamento_id, conta_bancaria_id, observacao, criado_por, criado_em)
                               VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, now())""",
                            (org_id, it["data"], tipo, v, desc, cat, forma, it["conta_id"], ((it["obs"] or "") + (" · possível transferência sem par" if it["tipo"] == "transferencia" else "")).strip(" ·") or None, uid))
                cont[tipo] += 1
                if it["cat_origem"] in ("editada",) and cat and not it["pendente"]:
                    aprender.append((desc, cat))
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
    partes = [f"{cont['receita']} receita(s)", f"{cont['despesa']} despesa(s)", f"{cont['transferencia']} transferência(s)", f"{cont['pagamento_fatura']} pagamento(s) de fatura", f"{cont['compra_cartao']} compra(s) no cartão"]
    flash("Importação concluída: " + ", ".join(p for p in partes if not p.startswith("0 ")) + (f". {cont['ignoradas']} linha(s) ficaram de fora" + (f" ({cont['bloqueadas']} pagamento(s) de fatura bloqueado(s): acima do em aberto ou já registrado)" if cont.get("bloqueadas") else "") + "." if cont["ignoradas"] else "."), "ok")
    alertas.registrar_acao(org_id, g.usuario_atual, "extrato bancário importado", f"{pend['arquivo']} — {sum(v for k, v in cont.items() if k not in ('ignoradas', 'bloqueadas'))} lançamentos", url_for("lanc.extrato", todos=1))
    return redirect(url_for("lanc.extrato", todos=1))

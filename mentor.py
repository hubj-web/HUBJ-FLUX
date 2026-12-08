# -*- coding: utf-8 -*-
"""Mentor de finanças: guia passo a passo desde o primeiro acesso + conversa com o Claude. Cada pessoa liga ou desliga o seu."""
import json
from datetime import date

from flask import Blueprint, flash, g, jsonify, redirect, render_template, request, url_for

import db
import ia
import mentor_db as mdb
import mentor_dicas as md
import mentor_logica as ml
from auth import login_required, requer_organizacao
from config import Config

mentor_bp = Blueprint("mentor", __name__, url_prefix="/mentor")


def _mes():
    return date.today().strftime("%Y-%m")


def _trilha(org_id, papel):
    """A trilha só existe para quem administra e se o módulo está ligado; para os demais o Mentor só conversa."""
    if papel not in ("super_admin", "admin_cliente"):
        return None
    try:
        import modulos
        import trilha as trilha_mod
        if not modulos.modulo_ativo(org_id, "trilha"):
            return None
        return trilha_mod.estado(org_id)[0]
    except Exception:
        try:
            db.get_conn().rollback()
        except Exception:
            pass
        return None


def contexto_ia(org_id, papel, caminho=None):
    """TUDO que sai do app para a IA, numa conversa do Mentor. Sem CPF, e-mail, nome de pessoa, observação, agência ou número de conta."""
    import mensal
    ctx = {"tela_atual": md.achar(caminho)[1][0] if caminho else None, "trilha": ml.trilha_para_ia(_trilha(org_id, papel))}
    try:
        ctx["planejamento"] = mensal._contexto_ia(org_id, mensal._carregar(org_id, 6))
    except Exception:
        try:
            db.get_conn().rollback()
        except Exception:
            pass
        ctx["planejamento"] = None
    ctx["contas_bancarias"] = [ml.conta_para_ia(c, db.saldo_atual_conta(c["id"], org_id)) for c in db.listar_contas_bancarias(org_id)]
    ctx["lancamentos_ultimos_75_dias"] = [ml.lancamento_para_ia(l) for l in mdb.ultimos_lancamentos(org_id)]
    ctx["compras_do_cartao_ultimos_75_dias"] = [ml.compra_cartao_para_ia(c) for c in mdb.compras_cartao_recentes(org_id)]
    return ctx


def _sistema(org_id, papel, caminho=None):
    return ml.montar_sistema(json.dumps(contexto_ia(org_id, papel, caminho), ensure_ascii=False), date.today().isoformat())


def _bloqueio(uid):
    """None se pode chamar a IA; senão, o motivo."""
    if not ia.configurada():
        return "O chat do Mentor ainda não foi ativado no servidor (falta a chave da IA). O passo a passo continua funcionando."
    if ml.limite_atingido(mdb.uso_mes(uid, _mes()), Config.MENTOR_LIMITE_MES):
        return f"Você usou as {Config.MENTOR_LIMITE_MES} mensagens do Mentor deste mês. Elas voltam no começo do próximo mês."
    return None


def _responder(u, pergunta, caminho=None):
    """O coração do chat (tela cheia e painel). Devolve {"ok", "erro", "texto", "acao": (url, rótulo) ou None}.
    Só conta no limite quando a IA realmente respondeu."""
    uid, org_id = u["id"], u["organizacao_id"]
    if not mdb.preferencias(uid)["ativo"]:
        return {"ok": False, "erro": "O Mentor está desligado. Ligue para conversar com ele."}
    if len(pergunta) < 3:
        return {"ok": False, "erro": "Escreva a sua pergunta."}
    if len(pergunta) > 600:
        return {"ok": False, "erro": "Pergunta muito longa (máximo de 600 caracteres)."}
    motivo = _bloqueio(uid)
    if motivo:
        return {"ok": False, "erro": motivo}
    historico = ia.montar_historico(mdb.listar_mensagens(uid, org_id, 10), pergunta)
    try:
        bruto = ia.chamar(_sistema(org_id, u["papel"], caminho), historico, max_tokens=1000)
    except ia.ErroIA as e:
        return {"ok": False, "erro": str(e)}
    texto, chave = ml.extrair_acao(bruto, set(md.ACOES))
    mdb.registrar_uso(uid, _mes())
    mdb.salvar_mensagem(uid, org_id, "pergunta", pergunta)
    mdb.salvar_mensagem(uid, org_id, "resposta", texto)
    return {"ok": True, "texto": texto, "acao": md.acao(chave) if chave else None}


@mentor_bp.route("/")
@login_required
@requer_organizacao
def index():
    u = g.usuario_atual
    prefs = mdb.preferencias(u["id"])
    if prefs["ativo"] and not prefs["boas_vindas_ok"]:
        mdb.dispensar_boas_vindas(u["id"])
    usadas = mdb.uso_mes(u["id"], _mes())
    return render_template("mentor.html", ativo=prefs["ativo"], trilha=_trilha(u["organizacao_id"], u["papel"]) if prefs["ativo"] else None,
                           mensagens=mdb.listar_mensagens(u["id"], u["organizacao_id"]) if prefs["ativo"] else [],
                           chat_pronto=ia.configurada(), pedidos=ml.PEDIDOS_RAPIDOS, prefill=request.args.get("q", ""),
                           restantes=max(0, Config.MENTOR_LIMITE_MES - usadas) if Config.MENTOR_LIMITE_MES else None, limite=Config.MENTOR_LIMITE_MES)


@mentor_bp.route("/ligar", methods=["POST"])
@login_required
@requer_organizacao
def ligar():
    mdb.definir_ativo(g.usuario_atual["id"], True)
    flash("Mentor ligado. Ele está no botão 🧭 no canto da tela.", "ok")
    return redirect(url_for("mentor.index"))


@mentor_bp.route("/desligar", methods=["POST"])
@login_required
@requer_organizacao
def desligar():
    mdb.definir_ativo(g.usuario_atual["id"], False)
    flash("Mentor desligado. Nada seu é enviado à IA. Para ligar de novo: Mais > Mentor de finanças.", "ok")
    return redirect(request.referrer if _mesma_origem(request.referrer) and "/mentor" not in (request.referrer or "") else url_for("mais.index"))


@mentor_bp.route("/dispensar", methods=["POST"])
@login_required
@requer_organizacao
def dispensar():
    mdb.dispensar_boas_vindas(g.usuario_atual["id"])
    return redirect(url_for("inicio.index"))


def _mesma_origem(url):
    from urllib.parse import urlparse
    return bool(url) and urlparse(url).netloc == request.host


@mentor_bp.route("/perguntar", methods=["POST"])
@login_required
@requer_organizacao
def perguntar():
    pergunta = (request.form.get("pergunta") or "").strip()
    r = _responder(g.usuario_atual, pergunta)
    if not r["ok"]:
        flash(r["erro"], "erro")
        return redirect(url_for("mentor.index", q=pergunta[:600]))  # a pergunta volta para a caixa, nada se perde
    return redirect(url_for("mentor.index") + "#fim")


# ---------- o painel flutuante (abre em cima da tela atual) ----------

def _avisos_atuais(u, caminho):
    """Situações reais que merecem um aviso agora. Qualquer falha vira lista vazia: o ícone nunca derruba uma tela."""
    try:
        import categorizacao_db
        admin = u["papel"] in ("super_admin", "admin_cliente")
        t = _trilha(u["organizacao_id"], u["papel"])
        link_tela = md.achar(caminho)[0]
        prox = t["proximo"] if t else None
        return ml.avisos(admin, prox, categorizacao_db.cobertura(u["organizacao_id"]) if admin else None,
                         mdb.dias_sem_lancar(u["organizacao_id"]), tela_atual_link=prox["link"] if prox and prox.get("link") and md.achar(prox["link"])[0] == link_tela else None)
    except Exception:
        try:
            db.get_conn().rollback()
        except Exception:
            pass
        return []


def _so_se_ativo():
    return mdb.preferencias(g.usuario_atual["id"])["ativo"]


@mentor_bp.route("/sinal")
@login_required
@requer_organizacao
def sinal():
    """O que o ícone mostra: pontinho laranja e, no máximo, UM balão por vez (e cada balão só aparece uma vez)."""
    u = g.usuario_atual
    prefs = mdb.preferencias(u["id"])
    if not prefs["ativo"] or not prefs["avisos"]:
        return jsonify(ponto=False, balao=None)
    caminho = request.args.get("caminho", "/")
    lista = _avisos_atuais(u, caminho)
    balao = None
    for a in lista:
        if not mdb.ja_viu(u["id"], a["chave"]):
            mdb.marcar_visto(u["id"], a["chave"]); balao = {"texto": a["texto"]}; break
    if not balao and caminho.split("?")[0] != "" and not caminho.startswith("/mentor"):
        prefixo, dica = md.achar(caminho)
        if prefixo != "generica" and not mdb.ja_viu(u["id"], md.chave_vista(prefixo)):
            mdb.marcar_visto(u["id"], md.chave_vista(prefixo))
            balao = {"texto": f"Primeira vez em “{dica[0]}”? Toque em mim e eu explico esta tela."}
    return jsonify(ponto=bool(lista), balao=balao)


@mentor_bp.route("/painel")
@login_required
@requer_organizacao
def painel():
    u = g.usuario_atual
    prefs = mdb.preferencias(u["id"])
    if not prefs["ativo"]:
        return ("", 403)
    caminho = request.args.get("caminho", "/")
    prefixo, dica = md.achar(caminho)
    if prefixo != "generica":
        mdb.marcar_visto(u["id"], md.chave_vista(prefixo))
    usadas = mdb.uso_mes(u["id"], _mes())
    return render_template("mentor_painel.html", dica=dica, acao=md.acao(dica[3]) if dica[3] else None, perguntas=md.perguntas(dica),
                           avisos_lista=[{**a, "acao_url": md.acao(a["acao"])} for a in _avisos_atuais(u, caminho)] if prefs["avisos"] else [],
                           avisos_ligados=prefs["avisos"], chat_pronto=ia.configurada(), caminho=caminho,
                           restantes=max(0, Config.MENTOR_LIMITE_MES - usadas) if Config.MENTOR_LIMITE_MES else None, limite=Config.MENTOR_LIMITE_MES)


@mentor_bp.route("/api/perguntar", methods=["POST"])
@login_required
@requer_organizacao
def api_perguntar():
    r = _responder(g.usuario_atual, (request.form.get("pergunta") or "").strip(), request.form.get("caminho", "/"))
    if not r["ok"]:
        return jsonify(ok=False, erro=r["erro"]), (403 if "desligado" in r["erro"] else 200)
    return jsonify(ok=True, html=str(ia.md_simples(r["texto"])), acao={"url": r["acao"][0], "rotulo": r["acao"][1]} if r["acao"] else None)


@mentor_bp.route("/api/visto", methods=["POST"])
@login_required
@requer_organizacao
def api_visto():
    chave = (request.form.get("chave") or "")[:80]
    if chave.startswith(("tela:", "aviso:")):
        mdb.marcar_visto(g.usuario_atual["id"], chave)
    return jsonify(ok=True)


@mentor_bp.route("/avisos", methods=["POST"])
@login_required
@requer_organizacao
def avisos():
    mdb.definir_avisos(g.usuario_atual["id"], request.form.get("ligado") == "1")
    return jsonify(ok=True)


@mentor_bp.route("/limpar", methods=["POST"])
@login_required
@requer_organizacao
def limpar():
    mdb.limpar_conversa(g.usuario_atual["id"], g.usuario_atual["organizacao_id"])
    flash("Conversa apagada.", "ok")
    return redirect(url_for("mentor.index"))


@mentor_bp.route("/contexto")
@login_required
@requer_organizacao
def contexto():
    """Transparência: mostra exatamente o que o Mentor recebe."""
    u = g.usuario_atual
    return render_template("mentor_contexto.html", instrucoes=ml.INSTRUCOES,
                           dados=json.dumps(contexto_ia(u["organizacao_id"], u["papel"]), ensure_ascii=False, indent=2))

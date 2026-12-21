# -*- coding: utf-8 -*-
"""Mentor de finanças: guia passo a passo desde o primeiro acesso + conversa com o Claude. Cada pessoa liga ou desliga o seu."""
import json
from datetime import date

from flask import Blueprint, flash, g, jsonify, redirect, render_template, request, url_for

import db
import ia
import ia_agregada
import mentor_db as mdb
import mentor_dicas as md
import mentor_logica as ml
import perfis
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


def contexto_ia(org_id, papel, caminho=None, acesso=None):
    """TUDO que sai do app para a IA, numa conversa do Mentor (modo AGREGADO): a tela, o passo da trilha, o que a pessoa pode abrir
    (textos do próprio app) e os totais por categoria/mês com percentuais. Nada de lançamentos, contas, descrições ou pessoas."""
    ctx = {"tela_atual": md.achar(caminho)[1][0] if caminho else None, "trilha": ml.trilha_para_ia(_trilha(org_id, papel))}
    if acesso is not None:
        ctx["acesso"] = {"perfil": acesso["perfil"], "liberado": [perfis.GRUPOS[k][0] for k in acesso["liberadas"]],
                         "nao_liberado": [{"tela": perfis.GRUPOS[k][0], "o_que_e": perfis.GRUPOS[k][1]} for k in acesso["bloqueadas"]]}
    try:
        ctx["totais_agregados"] = ia_agregada.contexto(org_id)
    except Exception:
        try:
            db.get_conn().rollback()
        except Exception:
            pass
        ctx["totais_agregados"] = None
    return ctx


def _acesso(u):
    """O que a pessoa pode/não pode abrir, para o Mentor orientar. None para quem administra."""
    if u["papel"] != "membro":
        return None
    ac = db.perfil_acesso(u["id"], u["organizacao_id"])
    tipo, mod = _tipo_e_modulos(u["organizacao_id"])
    return {"perfil": ac["perfil"], "liberadas": [k for k in perfis.relevantes(tipo, mod) if k in perfis.liberadas(ac["perfil"], ac["telas"])],
            "bloqueadas": perfis.bloqueadas("membro", ac["perfil"], ac["telas"], tipo, mod)}


def _tipo_e_modulos(org_id):
    import modulos
    r = db.query_one("SELECT tipo FROM organizacoes WHERE id = %s", (org_id,))
    tipo = r["tipo"] if r else "familia"
    return tipo, modulos.mapa_modulos(org_id, tipo)


def _sistema(org_id, papel, caminho=None, acesso=None):
    return ml.montar_sistema(json.dumps(contexto_ia(org_id, papel, caminho, acesso), ensure_ascii=False), date.today().isoformat())


def _responder(u, pergunta, caminho=None):
    """O coração do chat (tela cheia e painel). Só PERGUNTAS PRONTAS (ia_agregada.PERGUNTAS): texto livre é recusado e nunca enviado.
    O limite (100/mês) é do ESPAÇO e só conta quando a IA realmente respondeu. Devolve {"ok", "erro", "texto", "acao"}."""
    uid, org_id = u["id"], u["organizacao_id"]
    if not mdb.preferencias(uid)["ativo"]:
        return {"ok": False, "erro": "O Mentor está desligado. Ligue para conversar com ele."}
    if ia_agregada.pergunta_por_texto(pergunta) is None:
        return {"ok": False, "erro": "Escolha uma das perguntas prontas."}
    try:
        bruto = ia_agregada.consultar(org_id, _sistema(org_id, u["papel"], caminho, _acesso(u)), pergunta, max_tokens=1000)
    except ia.ErroIA as e:
        return {"ok": False, "erro": str(e)}
    texto, chave = ml.extrair_acao(bruto, set(md.ACOES))
    mdb.salvar_mensagem(uid, org_id, "pergunta", pergunta)
    mdb.salvar_mensagem(uid, org_id, "resposta", texto)
    return {"ok": True, "texto": texto, "acao": md.acao(chave) if chave else None}


def _chat(org_id):
    """(pronto, aviso): o chat existe se o administrador ligou a IA e o servidor tem a chave."""
    prefs = db.buscar_preferencias(org_id) or {}
    if not prefs.get("ia_ativa"):
        return False, "A IA está desligada para este espaço. Só o administrador pode ligar, em Mais > Assistente financeiro."
    if not ia.configurada():
        return False, "A IA ainda não foi ativada no servidor."
    return True, None


@mentor_bp.route("/")
@login_required
@requer_organizacao
def index():
    u = g.usuario_atual
    prefs = mdb.preferencias(u["id"])
    if prefs["ativo"] and not prefs["boas_vindas_ok"]:
        mdb.dispensar_boas_vindas(u["id"])
    pronto, aviso_chat = _chat(u["organizacao_id"])
    return render_template("mentor.html", ativo=prefs["ativo"], trilha=_trilha(u["organizacao_id"], u["papel"]) if prefs["ativo"] else None,
                           mensagens=mdb.listar_mensagens(u["id"], u["organizacao_id"]) if prefs["ativo"] else [],
                           chat_pronto=pronto, aviso_chat=aviso_chat, pedidos=ia_agregada.PERGUNTAS,
                           restantes=ia_agregada.restantes(u["organizacao_id"]), limite=Config.IA_LIMITE_MES)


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
    pronto, aviso_chat = _chat(u["organizacao_id"])
    return render_template("mentor_painel.html", dica=dica, acao=md.acao(dica[3]) if dica[3] else None,
                           perguntas=[ia_agregada.PERGUNTAS[k] for k in ia_agregada.PERGUNTAS_CHIPS],
                           avisos_lista=[{**a, "acao_url": md.acao(a["acao"])} for a in _avisos_atuais(u, caminho)] if prefs["avisos"] else [],
                           avisos_ligados=prefs["avisos"], chat_pronto=pronto, aviso_chat=aviso_chat, caminho=caminho,
                           restantes=ia_agregada.restantes(u["organizacao_id"]), limite=Config.IA_LIMITE_MES)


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
                           dados=json.dumps(contexto_ia(u["organizacao_id"], u["papel"], None, _acesso(u)), ensure_ascii=False, indent=2))


@mentor_bp.route("/liberacao", methods=["GET", "POST"])
@login_required
@requer_organizacao
def liberacao():
    """Quem não administra pede, em poucas palavras, uma tela que ainda não está liberada. O administrador recebe um aviso."""
    u = g.usuario_atual
    if u["papel"] != "membro":
        flash("Você administra este espaço: já pode abrir tudo e liberar para os outros em Configurações > Usuários.", "ok")
        return redirect(url_for("config.usuarios") if u["papel"] == "admin_cliente" else url_for("mais.index"))
    org_id = u["organizacao_id"]
    ac = _acesso(u)
    bloq = ac["bloqueadas"]
    if request.method == "POST":
        chaves = [k for k in dict.fromkeys(request.form.getlist("telas")) if k in bloq]
        nota = ml.limpar_texto((request.form.get("nota") or "").strip())[:200]
        if not chaves:
            flash("Marque pelo menos uma tela que você quer ver.", "erro")
            return redirect(url_for("mentor.liberacao"))
        admins = db.listar_admins_do_espaco(org_id)
        if not admins:
            flash("Não encontramos um administrador ativo para avisar. Fale com quem te convidou.", "erro")
            return redirect(url_for("mentor.liberacao"))
        nome = u.get("nome") or "Alguém da sua equipe"
        enviados = 0
        for k in chaves:
            titulo = f"Pedido de acesso: {perfis.GRUPOS[k][0]}"
            if db.pedido_recente(u["id"], org_id, titulo):
                continue
            msg = f"{nome} pediu para ver \"{perfis.GRUPOS[k][0]}\"." + (f" Motivo: {nota}" if nota else "") + f" Para liberar: Configurações > Usuários > {nome} > Personalizado. [u{u['id']}]"
            for a in admins:
                db.criar_notificacao(org_id, a["id"], "pedido_acesso", titulo, msg, url_for("config.usuarios"))
            enviados += 1
        flash("Pedido enviado ao administrador. Quando ele liberar, a tela aparece para você." if enviados else "Você já pediu isso hoje. O administrador já foi avisado.", "ok")
        return redirect(url_for("mais.index"))
    return render_template("mentor_liberacao.html", bloqueadas=[(k, perfis.GRUPOS[k][0], perfis.GRUPOS[k][1]) for k in bloq],
                           pre=request.args.get("grupo", ""), mentor_ativo_chat=mdb.preferencias(u["id"])["ativo"])

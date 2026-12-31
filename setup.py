# -*- coding: utf-8 -*-
"""Configuração inicial OBRIGATÓRIA do espaço.

Quem administra o espaço conclui 4 passos antes de lançar qualquer coisa e antes de convidar alguém:
  1. pagamento:  pelo menos uma conta bancária ou forma de pagamento ativa (saída: "uso só Pix");
  2. categorias: revisar as categorias padrão (pelo menos uma ativa);
  3. cartoes:    cartões ativos com dia de fechamento e de vencimento (saída: "não uso cartão de crédito");
  4. pessoas:    as pessoas do espaço (saída: "sou só eu").
Renda mensal e planejamento ficam opcionais.

Sem concluir, toda rota do espaço volta para cá (ver `bloqueio`), menos o necessário para fazer os passos, sair, as
páginas legais, Meus dados, exclusão e trocar de espaço. Quem entra depois (membro) não refaz nada: a trava é do espaço.
Cada passo vale enquanto o que ele pede continuar verdadeiro (por exemplo, "não uso cartão" deixa de valer se um cartão for cadastrado)."""
from flask import Blueprint, render_template, redirect, url_for, flash, g, request

import auditoria
import db
from auth import login_required, requer_organizacao, requer_papel

setup_bp = Blueprint("setup", __name__, url_prefix="/setup")

PASSOS = ("pagamento", "categorias", "cartoes", "pessoas")
# o que o administrador ainda pode abrir sem ter concluído (o resto do espaço volta para /setup)
LIBERADOS_ADMIN = ("/setup", "/configuracoes/formas-pagamento", "/configuracoes/contas", "/configuracoes/categorias",
                   "/configuracoes/cartoes", "/configuracoes/pessoas", "/meus-dados", "/exclusao", "/espaco/trocar", "/static")
LIBERADOS_MEMBRO = ("/setup/aguardando", "/meus-dados", "/exclusao", "/espaco/trocar", "/static")


def _liberado(caminho, prefixos):
    return any(caminho == p or caminho.startswith(p + "/") for p in prefixos)


def pendente(organizacao_id):
    """True se o espaço ainda não concluiu a configuração. Espaço sem linha de preferências não é travado
    (a migração 006 cria a linha de todos os espaços; os novos já nascem com ela)."""
    p = db.query_one("SELECT setup_concluido FROM organizacoes_preferencias WHERE organizacao_id = %s", (organizacao_id,))
    return bool(p) and not p["setup_concluido"]


def bloqueio(usuario, caminho):
    """Para onde mandar a pessoa se o espaço não concluiu a configuração, ou None se pode seguir."""
    if not usuario.get("organizacao_id") or usuario["papel"] == "super_admin" or not pendente(usuario["organizacao_id"]):
        return None
    g.setup_pendente = True
    if usuario["papel"] == "admin_cliente":
        return None if _liberado(caminho, LIBERADOS_ADMIN) else "/setup/"
    return None if _liberado(caminho, LIBERADOS_MEMBRO) else "/setup/aguardando"


def estado(organizacao_id):
    """O estado de cada passo, recalculado do banco a cada vez."""
    n = lambda sql: db.query_one(sql, (organizacao_id,))["n"]
    contas = n("SELECT COUNT(*) AS n FROM contas_bancarias WHERE organizacao_id = %s AND ativa")
    formas = db.query_all("SELECT id, nome FROM formas_pagamento WHERE organizacao_id = %s AND ativa ORDER BY nome", (organizacao_id,))
    categorias = n("SELECT COUNT(*) AS n FROM categorias WHERE organizacao_id = %s AND ativa")
    cartoes = db.query_all("SELECT id, nome, dia_fechamento, dia_vencimento FROM cartoes WHERE organizacao_id = %s AND ativo ORDER BY nome", (organizacao_id,))
    pessoas = db.query_all("SELECT id, nome FROM pessoas WHERE organizacao_id = %s AND disponivel_lancamento ORDER BY nome", (organizacao_id,))
    conf = {r["passo"]: r["escolha"] for r in db.query_all("SELECT passo, escolha FROM setup_passos WHERE organizacao_id = %s", (organizacao_id,))}
    incompletos = [c for c in cartoes if not c["dia_fechamento"] or not c["dia_vencimento"]]
    ok = {
        "pagamento": bool(conf.get("pagamento")) and (contas + len(formas)) > 0,
        "categorias": bool(conf.get("categorias")) and categorias > 0,
        "cartoes": (conf.get("cartoes") == "sem_cartao" and not cartoes) or (conf.get("cartoes") == "confirmado" and bool(cartoes) and not incompletos),
        "pessoas": bool(conf.get("pessoas")) and bool(pessoas),
    }
    return {"ok": ok, "tudo_ok": all(ok.values()), "conf": conf, "contas": contas, "formas": formas, "categorias": categorias,
            "cartoes": cartoes, "cartoes_incompletos": incompletos, "pessoas": pessoas}


def _confirmar(org_id, passo, escolha):
    db.execute("""INSERT INTO setup_passos (organizacao_id, passo, escolha, confirmado_por) VALUES (%s, %s, %s, %s)
                  ON CONFLICT (organizacao_id, passo) DO UPDATE SET escolha = EXCLUDED.escolha, confirmado_por = EXCLUDED.confirmado_por, confirmado_em = now()""",
               (org_id, passo, escolha, g.usuario_atual["id"]))


def _dia(txt):
    try:
        d = int(txt)
    except (TypeError, ValueError):
        return None
    return d if 1 <= d <= 31 else None


@setup_bp.route("/")
@login_required
@requer_organizacao
def index():
    org_id = g.usuario_atual["organizacao_id"]
    if g.usuario_atual["papel"] != "admin_cliente":
        return redirect(url_for("setup.aguardando") if pendente(org_id) else url_for("inicio.index"))
    prefs = db.buscar_preferencias(org_id) or {}
    return render_template("setup.html", organizacao=db.buscar_organizacao(org_id), e=estado(org_id),
                           concluido=bool(prefs.get("setup_concluido")), renda=bool(prefs.get("renda_mensal")))


@setup_bp.route("/aguardando")
@login_required
@requer_organizacao
def aguardando():
    org_id = g.usuario_atual["organizacao_id"]
    if not pendente(org_id):
        return redirect(url_for("inicio.index"))
    return render_template("setup_aguardando.html", organizacao=db.buscar_organizacao(org_id))


@setup_bp.route("/passo/<passo>", methods=["POST"])
@login_required
@requer_organizacao
@requer_papel("admin_cliente")
def passo(passo):
    org_id = g.usuario_atual["organizacao_id"]
    acao = request.form.get("acao", "")
    e = estado(org_id)
    if passo == "pagamento" and acao == "so_pix":
        pix = db.query_one("SELECT id FROM formas_pagamento WHERE organizacao_id = %s AND lower(nome) = 'pix' ORDER BY id LIMIT 1", (org_id,))
        if pix:
            db.execute("UPDATE formas_pagamento SET ativa = true WHERE id = %s AND organizacao_id = %s", (pix["id"], org_id))
        else:
            db.execute("INSERT INTO formas_pagamento (organizacao_id, nome, aplica_a) VALUES (%s, 'Pix', 'ambos')", (org_id,))
        _confirmar(org_id, "pagamento", "so_pix")
        flash("Anotado: você usa Pix.", "ok")
    elif passo == "pagamento" and acao == "confirmar":
        if e["contas"] + len(e["formas"]) == 0:
            flash("Deixe pelo menos uma conta ou forma de pagamento ativa, ou toque em “Uso só Pix”.", "erro")
        else:
            _confirmar(org_id, "pagamento", "confirmado")
    elif passo == "categorias" and acao == "confirmar":
        if not e["categorias"]:
            flash("Deixe pelo menos uma categoria ativa.", "erro")
        else:
            _confirmar(org_id, "categorias", "confirmado")
    elif passo == "cartoes" and acao == "novo":
        nome = (request.form.get("nome") or "").strip()[:100]
        fe, ve = _dia(request.form.get("dia_fechamento")), _dia(request.form.get("dia_vencimento"))
        if not nome or not fe or not ve:
            flash("Informe o nome do cartão e os dias de fechamento e de vencimento (1 a 31).", "erro")
        else:
            db.criar_cartao_manual(org_id, nome, None, fe, ve, None)
            flash(f"Cartão “{nome}” cadastrado.", "ok")
    elif passo == "cartoes" and acao == "sem_cartao":
        if e["cartoes"]:
            flash("Há cartões ativos cadastrados. Desative-os em Cartões ou confirme os cartões.", "erro")
        else:
            _confirmar(org_id, "cartoes", "sem_cartao")
            flash("Anotado: você não usa cartão de crédito. Dá para cadastrar um depois.", "ok")
    elif passo == "cartoes" and acao == "confirmar":
        if not e["cartoes"]:
            flash("Nenhum cartão ativo. Cadastre um ou toque em “Não uso cartão de crédito”.", "erro")
        elif e["cartoes_incompletos"]:
            flash("Informe o fechamento e o vencimento de: " + ", ".join(c["nome"] for c in e["cartoes_incompletos"]) + ".", "erro")
        else:
            _confirmar(org_id, "cartoes", "confirmado")
    elif passo == "pessoas" and acao == "nova":
        nome = (request.form.get("nome") or "").strip()[:150]
        if not nome:
            flash("Informe o nome da pessoa.", "erro")
        else:
            db.criar_pessoa_manual(org_id, nome)
            flash(f"“{nome}” cadastrada.", "ok")
    elif passo == "pessoas" and acao == "so_eu":
        eu = db.query_one("SELECT id FROM pessoas WHERE organizacao_id = %s AND usuario_id = %s ORDER BY id LIMIT 1", (org_id, g.usuario_atual["id"]))
        if eu:
            db.execute("UPDATE pessoas SET disponivel_lancamento = true WHERE id = %s AND organizacao_id = %s", (eu["id"], org_id))
        else:
            db.criar_pessoa_manual(org_id, (g.usuario_atual.get("nome") or "Eu")[:150], g.usuario_atual["id"])
        _confirmar(org_id, "pessoas", "so_eu")
    elif passo == "pessoas" and acao == "confirmar":
        if not e["pessoas"]:
            flash("Cadastre pelo menos uma pessoa, ou toque em “Sou só eu”.", "erro")
        else:
            _confirmar(org_id, "pessoas", "confirmado")
    else:
        flash("Passo desconhecido.", "erro")
    return redirect(url_for("setup.index") + "#" + (passo if passo in PASSOS else ""))


@setup_bp.route("/concluir", methods=["POST"])
@login_required
@requer_organizacao
@requer_papel("admin_cliente")
def concluir():
    org_id = g.usuario_atual["organizacao_id"]
    e = estado(org_id)
    if not e["tudo_ok"]:
        flash("Ainda falta concluir algum passo da configuração.", "erro")
        return redirect(url_for("setup.index"))
    db.execute("""UPDATE organizacoes_preferencias SET setup_concluido = true, setup_concluido_em = COALESCE(setup_concluido_em, now()),
                  setup_concluido_por = COALESCE(setup_concluido_por, %s) WHERE organizacao_id = %s""", (g.usuario_atual["id"], org_id))
    auditoria.registrar("setup_concluido", f"org:{org_id}", org_id=org_id)
    flash("Configuração inicial concluída! Agora você já pode lançar e convidar pessoas.", "ok")
    return redirect(url_for("inicio.index"))

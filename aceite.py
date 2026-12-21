# -*- coding: utf-8 -*-
"""Política de Privacidade, Termos de Uso e a tela de aceite.
As duas páginas de texto são públicas (qualquer pessoa pode ler antes de aceitar). A tela de aceite só existe para quem está logado e
só TRAVA o uso do app se ACEITE_OBRIGATORIO estiver ligado. O aceite fica na tabela `aceites` (só inclusão): quem, qual documento, qual versão, quando."""
from flask import Blueprint, flash, g, redirect, render_template, request, url_for

import auditoria
import db
import legal_versoes
from auth import login_required

aceite_bp = Blueprint("aceite", __name__)


def _ctx():
    return {"versoes": legal_versoes.VERSOES, "revisado": legal_versoes.textos_revisados()}


@aceite_bp.route("/privacidade")
def privacidade():
    return render_template("legal_privacidade.html", **_ctx())


@aceite_bp.route("/termos")
def termos():
    return render_template("legal_termos.html", **_ctx())


@aceite_bp.route("/piloto")
def piloto():
    """Termo do piloto: 1 página, pública (lida antes de entrar)."""
    return render_template("legal_piloto.html", **_ctx())


@aceite_bp.route("/aceite", methods=["GET", "POST"])
@login_required
def tela():
    u = g.usuario_atual
    falta = legal_versoes.faltando(db, u["id"])
    if request.method == "POST":
        if request.form.get("li_e_aceito") != "1":
            flash("Marque que você leu e aceita para continuar.", "erro")
            return redirect(url_for("aceite.tela"))
        for doc in falta:
            db.execute("INSERT INTO aceites (usuario_id, documento, versao, ip_truncado) VALUES (%s, %s, %s, %s) ON CONFLICT (usuario_id, documento, versao) DO NOTHING",
                       (u["id"], doc, legal_versoes.VERSOES[doc], auditoria._ip_da_requisicao()))
        if falta:
            auditoria.registrar("aceite_registrado", f"usuario:{u['id']}")
        return redirect(url_for("inicio.index"))
    if not falta:
        return redirect(url_for("inicio.index"))
    return render_template("aceite.html", falta=falta, obrigatorio=legal_versoes.aceite_obrigatorio(), **_ctx())

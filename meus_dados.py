# -*- coding: utf-8 -*-
"""Configurações > Meus dados: o administrador baixa tudo o que o app guarda sobre a organização dele (LGPD: portabilidade).
Só administrador da organização (Super Admin e membros recebem 403). Só leitura: nada é alterado; fica um registro no histórico."""
from datetime import datetime

from flask import Blueprint, Response, flash, g, redirect, render_template, url_for

import auditoria
import db
import exclusao
import exportacao
from auth import login_required, requer_organizacao, requer_papel

meus_dados_bp = Blueprint("meus_dados", __name__, url_prefix="/meus-dados")


def espacos_do_escopo(usuario):
    """O espaço em que a pessoa está + as outras organizações do MESMO cliente de que ela também é administradora. Nunca outro cliente."""
    ativo = db.query_one("SELECT id, cliente_id FROM organizacoes WHERE id = %s", (usuario["organizacao_id"],))
    ids = [ativo["id"]]
    if ativo["cliente_id"] is not None:
        ids += [e["id"] for e in db.listar_espacos_do_usuario(usuario["id"])
                if e["cliente_id"] == ativo["cliente_id"] and e["papel"] == "admin_cliente" and e["id"] != ativo["id"]]
    return sorted(set(ids))


@meus_dados_bp.route("/")
@login_required
@requer_organizacao
@requer_papel("admin_cliente")
def index():
    ids = espacos_do_escopo(g.usuario_atual)
    espacos = db.query_all("SELECT id, nome, tipo FROM organizacoes WHERE id = ANY(%s) ORDER BY (tipo <> 'familia'), nome", (ids,))
    ativo = db.query_one("SELECT id, nome FROM organizacoes WHERE id = %s", (g.usuario_atual["organizacao_id"],))
    baixou = exclusao.exportou_recentemente(g.usuario_atual["id"], ativo["id"])
    return render_template("meus_dados.html", espacos=espacos, espaco_ativo=ativo, baixou=baixou)


@meus_dados_bp.route("/exportar", methods=["POST"])
@login_required
@requer_organizacao
@requer_papel("admin_cliente")
def exportar():
    ids = espacos_do_escopo(g.usuario_atual)
    try:
        dados, _ = exportacao.gerar_zip(g.usuario_atual["id"], ids)
    except exportacao.ExportacaoDivergente:
        db.get_conn().rollback()
        flash("A exportação foi interrompida porque os números do arquivo não bateram com o banco. Nada foi entregue. Tente de novo e, se repetir, avise o suporte.", "erro")
        return redirect(url_for("meus_dados.index"))
    auditoria.registrar("exportacao", f"org:{g.usuario_atual['organizacao_id']}")
    nome = f"hubj-flux-meus-dados-{datetime.now().strftime('%Y-%m-%d')}.zip"
    return Response(dados, mimetype="application/zip", headers={
        "Content-Disposition": f'attachment; filename="{nome}"', "Cache-Control": "no-store", "X-Content-Type-Options": "nosniff"})

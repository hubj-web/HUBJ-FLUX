# -*- coding: utf-8 -*-
"""Exclusão de um espaço (organização) com prazo de arrependimento (LGPD: eliminação dos dados a pedido do titular).

Fluxo:
  1. O ADMINISTRADOR do espaço pede a exclusão em Meus dados, digitando o nome do espaço e o próprio e-mail e marcando que está ciente.
     Nada é apagado: o pedido fica "pendente" por 15 dias e o espaço fica só com a tela de cancelar/baixar os dados.
  2. Dentro dos 15 dias o administrador pode cancelar (tudo volta ao normal) ou baixar uma cópia dos dados.
  3. Depois do prazo, uma rotina diária apaga o espaço de uma vez (tudo ou nada, numa só transação), confere que não sobrou nada
     e registra em `exclusoes` apenas CONTAGENS de linhas (nunca valores, descrições ou nomes de pessoas).
O Super Admin NÃO apaga espaço (só suspende) e não vê dado financeiro."""
import json
import logging
import re
from datetime import datetime
from zoneinfo import ZoneInfo

import psycopg
from flask import Blueprint, flash, g, redirect, render_template, request, url_for

import auditoria
import db
import email_service
from auth import login_required, requer_organizacao

DIAS_ARREPENDIMENTO = 15
log = logging.getLogger("exclusao")
exclusao_bp = Blueprint("exclusao", __name__, url_prefix="/exclusao")


class PedidoInvalido(ValueError):
    """Mensagem já pronta para mostrar à pessoa."""


# ---------------------------------------------------------------- consultas simples
def pedido_pendente(org_id):
    return db.query_one("SELECT * FROM exclusoes WHERE organizacao_id = %s AND status = 'pendente'", (org_id,))


def exportou_recentemente(usuario_id, org_id):
    """A pessoa baixou uma cópia dos dados deste espaço nos últimos 30 dias? (só olha o histórico, que não guarda valores)"""
    return db.query_one(
        "SELECT max(ocorrido_em) AS quando FROM auditoria WHERE tipo = 'exportacao' AND usuario_id = %s AND organizacao_id = %s AND ocorrido_em > now() - interval '30 days'",
        (usuario_id, org_id))["quando"]


def _norm(txt):
    return re.sub(r"\s+", " ", (txt or "").strip()).casefold()


def _fmt(dt):
    return dt.astimezone(ZoneInfo("America/Sao_Paulo")).strftime("%d/%m/%Y")


def _destinatarios(org_id):
    return [r["email"] for r in db.query_all(
        """SELECT DISTINCT u.email FROM usuarios u LEFT JOIN acessos a ON a.usuario_id = u.id AND a.organizacao_id = %(o)s
            WHERE (u.organizacao_id = %(o)s OR a.id IS NOT NULL) AND u.status <> 'bloqueado' AND u.papel <> 'super_admin' AND u.email IS NOT NULL""", {"o": org_id})]


# ---------------------------------------------------------------- pedir / cancelar
def solicitar(usuario, org_id, nome_digitado, email_digitado, ciente):
    org = db.query_one("SELECT id, nome FROM organizacoes WHERE id = %s", (org_id,))
    if org is None:
        raise PedidoInvalido("Espaço não encontrado.")
    if _norm(nome_digitado) != _norm(org["nome"]):
        raise PedidoInvalido("O nome digitado não é igual ao nome do espaço. Nada foi pedido.")
    if _norm(email_digitado) != _norm(usuario["email"]):
        raise PedidoInvalido("O e-mail digitado não é o da sua conta. Nada foi pedido.")
    if not ciente:
        raise PedidoInvalido("Marque que você entendeu que, passado o prazo, os dados serão apagados para sempre.")
    exportou = exportou_recentemente(usuario["id"], org_id) is not None
    try:
        p = db.execute(
            """INSERT INTO exclusoes (organizacao_id, organizacao_nome, solicitado_por, exportou_antes, prazo_ate)
               VALUES (%s, %s, %s, %s, now() + make_interval(days => %s)) RETURNING *""",
            (org_id, org["nome"], usuario["id"], exportou, DIAS_ARREPENDIMENTO))
    except psycopg.errors.UniqueViolation:
        db.get_conn().rollback()
        raise PedidoInvalido("Já existe um pedido de exclusão em andamento para este espaço.")
    auditoria.registrar("exclusao_pedida", f"org:{org_id}", org_id=org_id, usuario_id=usuario["id"])
    for email in _destinatarios(org_id):
        try:
            email_service.enviar_exclusao_pedida(email, org["nome"], _fmt(p["prazo_ate"]))
        except Exception as e:  # e-mail é aviso; o pedido já está gravado
            log.warning("exclusao_email_falhou erro=%s", type(e).__name__)
    return p


def cancelar(usuario, org_id):
    p = db.execute("UPDATE exclusoes SET status = 'cancelada', cancelada_em = now() WHERE organizacao_id = %s AND status = 'pendente' RETURNING *", (org_id,))
    if p is None:
        return None
    auditoria.registrar("exclusao_cancelada", f"org:{org_id}", org_id=org_id, usuario_id=usuario["id"])
    org = db.query_one("SELECT nome FROM organizacoes WHERE id = %s", (org_id,))
    for email in _destinatarios(org_id):
        try:
            email_service.enviar_exclusao_cancelada(email, org["nome"])
        except Exception as e:
            log.warning("exclusao_email_falhou erro=%s", type(e).__name__)
    return p


# ---------------------------------------------------------------- execução definitiva
def _plano_de_apagar(cur, org_id):
    """Descobre, no próprio banco, TUDO o que pertence ao espaço (pelas chaves estrangeiras) e em que ordem apagar.
    A ordem importa: se o banco apagasse 'em cascata' e uma tabela filha ainda apontasse para a mãe, a exclusão falharia.
    Por isso as linhas são apagadas filhas-primeiro, uma tabela por vez, e só depois o espaço em si.
    Devolve [(tabela, condição SQL com apelido x)], na ordem certa."""
    org = int(org_id)
    cur.execute("""SELECT c.conrelid::regclass::text AS filho, a.attname AS col, c.confrelid::regclass::text AS pai, pa.attname AS pcol, c.confdeltype AS acao
                     FROM pg_constraint c JOIN pg_attribute a ON a.attrelid = c.conrelid AND a.attnum = c.conkey[1]
                     JOIN pg_attribute pa ON pa.attrelid = c.confrelid AND pa.attnum = c.confkey[1]
                    WHERE c.contype = 'f' AND array_length(c.conkey, 1) = 1 AND c.connamespace = current_schema()::regnamespace""")
    fks = cur.fetchall()
    cascata = {}
    for f in fks:
        if f["acao"] == "c":
            cascata.setdefault(f["filho"], []).append(f)
    PARES = ("clientes", "usuarios")  # não são "donos": ligar por eles puxaria dados de outros espaços

    def cond(t, al, vistos=()):
        partes = []
        for f in cascata.get(t, []):
            if f["pai"] == "organizacoes":
                partes.append(f'{al}."{f["col"]}" = {org}')
            elif f["pai"] not in PARES and f["pai"] not in vistos:
                novo = al + "p"
                sub = cond(f["pai"], novo, vistos + (t,))
                if sub:
                    partes.append(f'EXISTS (SELECT 1 FROM {f["pai"]} {novo} WHERE {novo}."{f["pcol"]}" = {al}."{f["col"]}" AND {sub})')
        return "(" + " OR ".join(partes) + ")" if partes else ""

    donas = {t: cond(t, "x") for t in cascata if t not in ("organizacoes",)}
    donas = {t: c for t, c in donas.items() if c}
    # ordem: quem é apontado (sem cascata) só depois de quem aponta
    antes = {t: set() for t in donas}  # t -> tabelas que precisam ser apagadas antes de t
    for f in fks:
        if f["acao"] in ("a", "r") and f["pai"] in donas and f["filho"] in donas and f["pai"] != f["filho"]:
            antes[f["pai"]].add(f["filho"])
    ordem, prontos = [], set()
    while len(ordem) < len(donas):
        livres = sorted(t for t in donas if t not in prontos and antes[t] <= prontos)
        if not livres:
            raise RuntimeError("ciclo_de_dependencias")
        for t in livres:
            ordem.append(t)
            prontos.add(t)
    return [(t, donas[t]) for t in ordem]


def _soltar_referencias_a_usuarios(cur, ids):
    """Quem vai embora com o espaço pode estar citado (criado_por etc.) em linhas de OUTROS espaços. Essas linhas não são apagadas:
    a referência à pessoa é zerada (ou, se a coluna é obrigatória, o convite dela é revogado)."""
    cur.execute("""SELECT c.conrelid::regclass::text AS tabela, a.attname AS coluna, a.attnotnull AS obrigatoria
                     FROM pg_constraint c JOIN pg_attribute a ON a.attrelid = c.conrelid AND a.attnum = c.conkey[1]
                    WHERE c.contype = 'f' AND c.confrelid = 'usuarios'::regclass AND c.confdeltype IN ('a', 'r') AND array_length(c.conkey, 1) = 1""")
    for r in cur.fetchall():
        t, col = r["tabela"], r["coluna"]
        if r["obrigatoria"]:
            cur.execute(f'DELETE FROM {t} WHERE "{col}" = ANY(%s)', (ids,))
        else:
            cur.execute(f'UPDATE {t} SET "{col}" = NULL WHERE "{col}" = ANY(%s)', (ids,))


def executar(pedido_id):
    """Apaga o espaço do pedido, se o prazo venceu. Tudo ou nada. Devolve True se apagou, False se não era para apagar ou se falhou."""
    conn = db.get_conn()
    try:
        with conn.cursor() as cur:
            cur.execute("SELECT * FROM exclusoes WHERE id = %s AND status = 'pendente' AND prazo_ate <= now() FOR UPDATE", (pedido_id,))
            p = cur.fetchone()
            if p is None:
                conn.rollback()
                return False
            org = p["organizacao_id"]
            cur.execute("SELECT cliente_id FROM organizacoes WHERE id = %s", (org,))
            o = cur.fetchone()
            contagens = {}
            if o:
                # quem tinha ESTE espaço como principal mas tem acesso a outro não perde a conta: passa a ter o outro como principal
                cur.execute(
                    """UPDATE usuarios u SET organizacao_id = x.outra, papel = x.papel
                         FROM (SELECT DISTINCT ON (a.usuario_id) a.usuario_id, a.organizacao_id AS outra, a.papel
                                 FROM acessos a WHERE a.organizacao_id <> %(o)s
                                  AND a.usuario_id IN (SELECT id FROM usuarios WHERE organizacao_id = %(o)s)
                                ORDER BY a.usuario_id, a.criado_em) x
                        WHERE u.id = x.usuario_id AND u.organizacao_id = %(o)s""", {"o": org})
                cur.execute("SELECT id FROM usuarios WHERE organizacao_id = %s AND papel <> 'super_admin'", (org,))
                _soltar_referencias_a_usuarios(cur, [r["id"] for r in cur.fetchall()])
                plano = _plano_de_apagar(cur, org)
                for tabela, condicao in plano:
                    cur.execute(f"DELETE FROM {tabela} x WHERE {condicao}")
                    if cur.rowcount:
                        contagens[tabela] = cur.rowcount
                cur.execute("DELETE FROM organizacoes WHERE id = %s", (org,))
                if o["cliente_id"] is not None:  # o cliente some só se ficou sem nenhum espaço
                    cur.execute("DELETE FROM clientes c WHERE c.id = %s AND NOT EXISTS (SELECT 1 FROM organizacoes x WHERE x.cliente_id = c.id)", (o["cliente_id"],))
                # conferência: não pode sobrar NADA do espaço
                for tabela, condicao in plano:
                    cur.execute(f"SELECT count(*) AS n FROM {tabela} x WHERE {condicao}")
                    if cur.fetchone()["n"]:
                        raise RuntimeError("sobrou_dado")
            cur.execute("UPDATE exclusoes SET status = 'executada', executada_em = now(), contagens = %s::jsonb WHERE id = %s",
                        (json.dumps(contagens), pedido_id))
        conn.commit()
    except Exception as e:  # tudo ou nada: nada foi apagado e o pedido continua pendente para a próxima rodada
        conn.rollback()
        log.error("exclusao_falhou pedido=%s erro=%s", pedido_id, type(e).__name__)
        return False
    auditoria.registrar("org_excluida", f"org:{org}", org_id=org, usuario_id=p["solicitado_por"])
    return True


def executar_vencidas():
    """Chamada pela rotina diária. Executa um pedido por vez; um com problema não impede os outros."""
    ids = [r["id"] for r in db.query_all("SELECT id FROM exclusoes WHERE status = 'pendente' AND prazo_ate <= now() ORDER BY prazo_ate")]
    feitas = sum(1 for i in ids if executar(i))
    return {"vencidas": len(ids), "executadas": feitas, "falhas": len(ids) - feitas}


@exclusao_bp.route("/tarefa")
def tarefa():
    """Rotina diária (cron) que apaga os espaços cujo prazo venceu. Protegida por CRON_SECRET; sem o segredo certo a rota nem existe (404)."""
    import hmac
    from flask import abort
    from config import Config
    segredo = Config.CRON_SECRET
    if not segredo or not hmac.compare_digest(request.args.get("token", ""), segredo):
        abort(404)
    import retencao
    return {"ok": True, **executar_vencidas(), **retencao.rotina_diaria()}


# ---------------------------------------------------------------- telas
def _so_admin():
    return g.usuario_atual["papel"] == "admin_cliente"


@exclusao_bp.route("/")
@login_required
@requer_organizacao
def index():
    p = pedido_pendente(g.usuario_atual["organizacao_id"])
    if p is None:
        return redirect(url_for("meus_dados.index") if _so_admin() else url_for("inicio.index"))
    org = db.query_one("SELECT nome FROM organizacoes WHERE id = %s", (p["organizacao_id"],))
    return render_template("exclusao.html", pedido=p, org=org, admin=_so_admin(), prazo=_fmt(p["prazo_ate"]),
                           dias=max(0, (p["prazo_ate"] - datetime.now(p["prazo_ate"].tzinfo)).days))


@exclusao_bp.route("/solicitar", methods=["POST"])
@login_required
@requer_organizacao
def solicitar_rota():
    if not _so_admin():
        from flask import abort
        abort(403)
    try:
        p = solicitar(g.usuario_atual, g.usuario_atual["organizacao_id"], request.form.get("nome_espaco"),
                      request.form.get("email_confirmacao"), request.form.get("ciente") == "1")
    except PedidoInvalido as e:
        flash(str(e), "erro")
        return redirect(url_for("meus_dados.index"))
    flash(f"Pedido registrado. Nada foi apagado ainda: você tem até {_fmt(p['prazo_ate'])} para desistir.", "ok")
    return redirect(url_for("exclusao.index"))


@exclusao_bp.route("/cancelar", methods=["POST"])
@login_required
@requer_organizacao
def cancelar_rota():
    if not _so_admin():
        from flask import abort
        abort(403)
    if cancelar(g.usuario_atual, g.usuario_atual["organizacao_id"]):
        flash("Exclusão cancelada. Seu espaço voltou ao normal e nada foi apagado.", "ok")
    return redirect(url_for("inicio.index"))

# -*- coding: utf-8 -*-
"""Convites com validade e uso único.

- O convite vale 7 dias e só uma vez: depois do primeiro acesso, o link para de servir.
- O link NÃO dá acesso sozinho: quem entra é sempre quem faz login com o Google usando exatamente o e-mail convidado (e verificado).
- Guardamos só o hash do código (nunca o código em si); revogar = remover a pessoa (ou reenviar, que invalida o convite anterior).
- Quem foi convidado antes desta regra (sem registro de convite) continua entrando: nunca trancamos ninguém por causa da mudança."""
import hashlib
import secrets

from flask import Blueprint, render_template

import db

VALIDADE_DIAS = 7
convite_bp = Blueprint("convite", __name__)


def _hash(token):
    return hashlib.sha256((token or "").encode("utf-8")).hexdigest()


def mascarar(email):
    nome, _, dominio = (email or "").partition("@")
    return f"{nome[:1]}***@{dominio}" if dominio else "***"


def criar(org_id, email, papel, criado_por):
    """Cria um convite novo (e invalida o anterior ainda aberto do mesmo e-mail neste espaço). Devolve o código para o link."""
    email = email.strip().lower()
    db.execute("""UPDATE convites SET expira_em = now() WHERE organizacao_id = %s AND lower(email) = %s
                  AND aceito_em IS NULL AND expira_em > now()""", (org_id, email))
    token = secrets.token_urlsafe(32)
    db.execute("""INSERT INTO convites (organizacao_id, email, papel_pretendido, token, criado_por, expira_em)
                  VALUES (%s, %s, %s, %s, %s, now() + make_interval(days => %s))""",
               (org_id, email, papel, _hash(token), criado_por, VALIDADE_DIAS))
    return token


def _estado(row):
    if row is None:
        return "legado"
    if row["aceito_em"] is not None:
        return "usado"
    return "expirado" if row["expira_em"] <= row["agora"] else "valido"


def estado_do_usuario(usuario):
    """Do ÚLTIMO convite deste e-mail neste espaço: valido | expirado | usado | legado (sem registro). Devolve (estado, expira_em)."""
    row = db.query_one("""SELECT aceito_em, expira_em, now() AS agora FROM convites
                          WHERE organizacao_id = %s AND lower(email) = %s ORDER BY id DESC LIMIT 1""",
                       (usuario["organizacao_id"], (usuario["email"] or "").strip().lower()))
    return _estado(row), (row or {}).get("expira_em")


def marcar_aceito(usuario):
    """Primeiro acesso: o convite aberto vira usado. Devolve True se havia um."""
    row = db.execute("""UPDATE convites SET aceito_em = now() WHERE organizacao_id = %s AND lower(email) = %s
                        AND aceito_em IS NULL AND expira_em > now() RETURNING id""",
                     (usuario["organizacao_id"], (usuario["email"] or "").strip().lower()))
    return row is not None


def por_token(token):
    row = db.query_one("""SELECT c.email, c.aceito_em, c.expira_em, now() AS agora, o.nome AS organizacao_nome,
                                 EXISTS (SELECT 1 FROM usuarios u WHERE u.organizacao_id = c.organizacao_id AND lower(u.email) = lower(c.email)
                                         AND u.status = 'pendente') AS ainda_pendente
                          FROM convites c JOIN organizacoes o ON o.id = c.organizacao_id WHERE c.token = %s""", (_hash(token),))
    if row is None:
        return "inexistente", None
    if row["aceito_em"] is None and not row["ainda_pendente"]:  # a pessoa foi removida (convite revogado)
        return "expirado", row
    return _estado(row), row


@convite_bp.route("/login/convite/<token>")
def abrir(token):
    estado, row = por_token(token)
    return render_template("convite.html", estado=estado, convite=row,
                           email_mascarado=mascarar(row["email"]) if row else None), (200 if estado == "valido" else 410 if estado != "inexistente" else 404)

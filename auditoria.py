# -*- coding: utf-8 -*-
"""Histórico de acesso e de alterações sensíveis (tabela `auditoria`, só inclusão).

REGRA: aqui entra apenas QUEM fez, O QUÊ (tipo fixo), SOBRE QUAL registro (rótulo curto `tipo:id`) e QUANDO.
Nunca valor financeiro, descrição, nome de estabelecimento nem e-mail. O rótulo é validado, então texto livre não passa.
Registrar nunca derruba a requisição: se a gravação falhar, o app segue e o log leva só o tipo do erro."""
import re
import ipaddress

from flask import g, has_request_context, request, current_app

import db

TIPOS = frozenset({
    "login", "exportacao",
    "convite_aceito", "convite_reenviado", "convite_criado", "acesso_concedido", "perfil_alterado", "usuario_removido", "usuario_bloqueado", "usuario_reativado",
    "org_criada", "org_suspensa", "org_reativada", "org_excluida", "aceite_registrado", "exclusao_pedida", "exclusao_cancelada", "limite_alterado", "modulo_alterado", "espaco_empresa_criado",
    "lista_assumida", "lista_finalizada", "lista_encerrada", "setup_concluido", "ia_ligada", "ia_desligada",
})
_ALVO = re.compile(r"^[a-z_]{2,20}:\d{1,12}$")


def ip_truncado(texto):
    """IPv4 vira /24 (a.b.c.0); IPv6 mantém só os 3 primeiros blocos. Texto inválido vira None."""
    try:
        ip = ipaddress.ip_address((texto or "").strip())
    except ValueError:
        return None
    if ip.version == 4:
        a, b, c, _ = ip.packed
        return f"{a}.{b}.{c}.0"
    return str(ipaddress.IPv6Address(ip.packed[:6] + bytes(10)))


def _ip_da_requisicao():
    if not has_request_context():
        return None
    enc = (request.headers.get("X-Forwarded-For") or "").split(",")[0].strip()  # Railway põe o IP do cliente primeiro
    return ip_truncado(enc or request.remote_addr)


def registrar(tipo, alvo=None, org_id=None, usuario_id=None):
    """Grava uma linha de histórico. Devolve True se gravou. Nunca levanta exceção."""
    try:
        if tipo not in TIPOS:
            raise ValueError("tipo")
        if alvo is not None and not _ALVO.match(str(alvo)):
            raise ValueError("alvo")
        u = (g.get("usuario_atual") or {}) if has_request_context() else {}
        usuario_id = usuario_id if usuario_id is not None else u.get("id")
        org_id = org_id if org_id is not None else u.get("organizacao_id")
        db.execute("INSERT INTO auditoria (organizacao_id, usuario_id, tipo, alvo, ip_truncado) VALUES (%s, %s, %s, %s, %s)",
                   (org_id, usuario_id, tipo, alvo, _ip_da_requisicao()))
        return True
    except Exception as e:  # o histórico não pode quebrar o uso; o log leva só o tipo do erro, nunca a mensagem
        try:
            motivo = e.args[0] if isinstance(e, ValueError) and e.args and e.args[0] in ("tipo", "alvo") else "-"  # só os nossos motivos fixos
            current_app.logger.warning("auditoria_nao_gravada tipo=%s erro=%s motivo=%s", tipo, type(e).__name__, motivo)
            db.get_conn().rollback()
        except Exception:
            pass
        return False

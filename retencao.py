# -*- coding: utf-8 -*-
"""Retenção: o histórico de acesso (`auditoria`) guarda 12 meses e depois é apagado sozinho, pela rotina diária.
O banco continua impedindo qualquer alteração e qualquer exclusão do histórico, com UMA exceção controlada (ver privacidade_retencao_em_blocos.sql):
só linhas com mais de 12 meses, só quando esta rotina liga o aviso `hubj.limpeza_auditoria` dentro da própria transação.
Nunca toca em `aceites` (prova do aceite) nem em `exclusoes` (prova de que a exclusão foi feita)."""
import logging

import db

MESES = 12  # tem de ser igual ao do gatilho no banco
log = logging.getLogger("retencao")


def limpar_auditoria():
    """Apaga o histórico com mais de 12 meses. Devolve quantas linhas saíram. Falha só no log (por tipo de erro) e nunca derruba a rotina."""
    conn = db.get_conn()
    try:
        with conn.cursor() as cur:
            cur.execute("SET LOCAL hubj.limpeza_auditoria = 'on'")
            cur.execute("DELETE FROM auditoria WHERE ocorrido_em < now() - make_interval(months => %s)", (MESES,))
            apagadas = cur.rowcount
        conn.commit()  # ao terminar a transação o aviso desliga sozinho
        if apagadas:
            log.info("retencao_auditoria apagadas=%s", apagadas)
        return apagadas
    except Exception as e:
        conn.rollback()
        log.warning("retencao_auditoria_falhou erro=%s", type(e).__name__)
        return 0


def rotina_diaria():
    return {"auditoria_apagadas": limpar_auditoria()}

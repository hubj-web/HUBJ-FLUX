# -*- coding: utf-8 -*-
"""Configuração lida automaticamente pelo gunicorn (arquivo ./gunicorn.conf.py).
Antes de abrir a porta, aplica as migrações do banco (migrar.py). Se uma falhar, o gunicorn não sobe."""


def on_starting(server):
    import migrar
    try:
        migrar.na_subida(log=server.log.info)
    except migrar.MigracaoFalhou as e:
        server.log.error(f"migracoes: ERRO: {e}")
        raise SystemExit(1)

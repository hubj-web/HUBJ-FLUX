# -*- coding: utf-8 -*-
"""Configuração lida automaticamente pelo gunicorn (arquivo ./gunicorn.conf.py).
Antes de abrir a porta, aplica as migrações do banco (migrar.py). Se uma falhar, o erro vai para o log e para /saude
(que passa a responder 503), e o app sobe com o que já existia, para o site não cair."""


def on_starting(server):
    import migrar
    try:
        migrar.na_subida(log=server.log.info)
    except migrar.MigracaoFalhou as e:
        server.log.error(f"migracoes: ERRO: {e}")

# -*- coding: utf-8 -*-
"""Configuração lida automaticamente pelo gunicorn (arquivo ./gunicorn.conf.py).
Cada worker, antes de atender o primeiro pedido, aplica as migrações do banco (migrar.py); a trava do Postgres garante que
só um aplica e os outros só conferem. Se uma falhar, o erro vai para o log e para /saude (que passa a responder 503),
e o app segue com o que já existia, para o site não cair.
(Roda no worker, e não no processo mestre, porque no Coolify o mestre não conseguia abrir a conexão com SSL na subida.)"""


def post_worker_init(worker):
    import migrar
    try:
        migrar.na_subida(log=worker.log.info)
    except migrar.MigracaoFalhou as e:
        worker.log.error(f"migracoes: ERRO: {e}")

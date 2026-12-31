# -*- coding: utf-8 -*-
"""Migrações automáticas do banco: aplica os arquivos de migracoes/ (NNN_nome.sql), em ordem, uma única vez cada.

Roda sozinho ao subir o app (gunicorn.conf.py, antes de abrir a porta) e também à mão:
    python migrar.py              aplica o que falta
    python migrar.py --pendentes  só mostra o que falta, sem gravar nada

Regras:
- cada arquivo roda numa transação só (tudo ou nada) e fica registrado em `migracoes_aplicadas` com o SHA-256 do conteúdo;
- se um arquivo já aplicado for alterado depois, nada roda e o app não sobe (crie um arquivo novo com o próximo número);
- se um SQL falhar, ele é desfeito por inteiro e nada é registrado; o app sobe assim mesmo, mas /saude responde 503 com
  "migracoes": "falhou" e o motivo (sem dados), para o Coolify não trocar de versão (com verificação de saúde ligada)
  e para o erro ficar visível sem abrir o servidor;
- dois containers subindo juntos não aplicam em dobro (trava do próprio Postgres);
- MIGRAR_NA_SUBIDA=0 desliga a aplicação automática na subida (o comando manual continua funcionando);
- o log mostra só nomes de arquivo e tempos; nunca a conexão nem dados.
Os SQL devem poder rodar de novo sem efeito (IF NOT EXISTS) e não usar CREATE INDEX CONCURRENTLY (não roda em transação)."""
import hashlib
import os
import re
import sys
import time

import psycopg

PASTA = os.path.join(os.path.dirname(os.path.abspath(__file__)), "migracoes")
TRAVA = 7243051118  # número fixo da trava (pg_advisory_lock) das migrações do HUB-J FLUX
NOME_OK = re.compile(r"^\d{3}_[a-z0-9_]+\.sql$")
CONTROLE = ("CREATE TABLE IF NOT EXISTS migracoes_aplicadas (nome VARCHAR(120) PRIMARY KEY, sha256 CHAR(64) NOT NULL, "
            "aplicada_em TIMESTAMPTZ NOT NULL DEFAULT now())")


# o que aconteceu na subida, lido por /saude (o gunicorn roda isto no processo mestre, antes de criar os workers)
ESTADO = {"situacao": "nao_rodou"}


class MigracaoFalhou(Exception):
    """Uma migração não pôde ser aplicada (ou um arquivo já aplicado foi alterado). O app não deve subir."""


def arquivos(pasta=PASTA):
    """[(nome, sql, sha256)] em ordem de número. Recusa nome fora do padrão e número repetido."""
    if not os.path.isdir(pasta):
        return []
    nomes = sorted(n for n in os.listdir(pasta) if n.endswith(".sql"))
    ruins = [n for n in nomes if not NOME_OK.match(n)]
    if ruins:
        raise MigracaoFalhou(f"arquivo fora do padrão NNN_nome.sql: {', '.join(ruins)}")
    numeros = [n[:3] for n in nomes]
    if len(set(numeros)) != len(numeros):
        raise MigracaoFalhou("dois arquivos de migração com o mesmo número")
    saida = []
    for n in nomes:
        with open(os.path.join(pasta, n), "rb") as f:
            bruto = f.read()
        saida.append((n, bruto.decode("utf-8"), hashlib.sha256(bruto).hexdigest()))
    return saida


TENTATIVAS = 6
ESPERA = (1, 2, 3, 5, 8)  # ~19s no total: na subida do container a rede ou o banco podem ainda não estar prontos


def _motivo_conexao(e):
    """Classifica a falha de conexão sem repetir a mensagem do driver (que traz o endereço do servidor)."""
    m = str(e).lower()
    for trecho, motivo in (("translate host name", "nome do servidor não encontrado"), ("name or service not known", "nome do servidor não encontrado"),
                           ("temporary failure in name resolution", "nome do servidor não encontrado"), ("connection refused", "conexão recusada"),
                           ("timeout", "tempo esgotado"), ("timed out", "tempo esgotado"), ("password authentication failed", "usuário ou senha recusados"),
                           ("does not exist", "banco ou usuário inexistente"), ("ssl", "problema de SSL"), ("no pg_hba", "acesso não liberado (pg_hba)"),
                           ("too many", "conexões demais")):
        if trecho in m:
            return motivo
    return "outro motivo"


def _mensagem_limpa(e):
    """Primeira linha da mensagem do driver, sem endereço, IP nem porta do servidor (a senha nunca aparece nela)."""
    m = str(e).strip().splitlines()[0] if str(e).strip() else ""
    m = re.sub(r'at "[^"]*"', 'at "<servidor>"', m)
    m = re.sub(r"\(\d{1,3}(\.\d{1,3}){3}\)|\([0-9a-fA-F:]{3,}\)", "(<ip>)", m)
    m = re.sub(r"port \d+", "port <n>", m)
    m = re.sub(r'(user|database) "[^"]*"', r'\1 "<...>"', m)
    return m[:200]


def _conectar(url):
    # conexão própria (comando manual e testes): a mesma forma do db.py
    return psycopg.connect(url, sslmode="require", autocommit=True)


def conexao_como_o_app():
    """Abre a conexão exatamente pelo db.get_conn() do app (o mesmo caminho que as telas usam), em modo autocommit.
    No servidor, o jeito de conectar pode ter sido ajustado no próprio ambiente; assim o migrador nunca diverge do app."""
    import flask
    import db
    from app import app as _app
    with _app.app_context():
        conn = db.get_conn()
        flask.g.pop("db_conn", None)  # a conexão fica com o migrador; o fim do contexto não a fecha
    from psycopg.rows import tuple_row
    conn.row_factory = tuple_row
    conn.autocommit = True
    return conn


def aplicar(url=None, pasta=PASTA, log=print, so_listar=False, conectar=None):
    """Aplica o que falta. Devolve a lista de nomes aplicados (ou pendentes, com so_listar). Levanta MigracaoFalhou.
    conectar: função que devolve a conexão (na subida, conexao_como_o_app); sem ela, conecta pela DATABASE_URL."""
    if conectar is None:
        url = url or os.environ.get("DATABASE_URL")
        if not url:
            raise MigracaoFalhou("DATABASE_URL não definida")
        conectar = lambda: _conectar(url)
    lista = arquivos(pasta)
    feitas = []
    conn = None
    for tentativa in range(TENTATIVAS):
        try:
            conn = conectar()
            break
        except psycopg.Error as e:
            motivo = _motivo_conexao(e)
            if tentativa + 1 == TENTATIVAS:
                raise MigracaoFalhou(f"sem conexão com o banco ({type(e).__name__}: {motivo}, {TENTATIVAS} tentativas): {_mensagem_limpa(e)}") from None
            log(f"migracoes: banco ainda não respondeu ({motivo}); nova tentativa em {ESPERA[tentativa]}s")
            time.sleep(ESPERA[tentativa])
    with conn:
        conn.execute("SET lock_timeout = '60s'")
        try:
            conn.execute("SELECT pg_advisory_lock(%s)", (TRAVA,))
        except psycopg.Error as e:
            raise MigracaoFalhou(f"outra migração segura a trava há mais de 60s ({type(e).__name__})") from None
        try:
            conn.execute(CONTROLE)
            ja = {r[0]: r[1] for r in conn.execute("SELECT nome, sha256 FROM migracoes_aplicadas").fetchall()}
            alteradas = [n for n, _, h in lista if n in ja and ja[n] != h]
            if alteradas:
                raise MigracaoFalhou(f"arquivo já aplicado foi alterado: {', '.join(alteradas)} (crie um arquivo novo com o próximo número)")
            for nome, sql, sha in lista:
                if nome in ja:
                    continue
                if so_listar:
                    feitas.append(nome)
                    continue
                t0 = time.monotonic()
                try:
                    with conn.transaction():
                        conn.execute(sql)
                        conn.execute("INSERT INTO migracoes_aplicadas (nome, sha256) VALUES (%s, %s)", (nome, sha))
                except psycopg.Error as e:
                    diag = getattr(e, "diag", None)
                    detalhe = (getattr(diag, "message_primary", None) or "").splitlines()[0][:200] if diag else ""
                    raise MigracaoFalhou(f"{nome} falhou e foi desfeita: {type(e).__name__} {detalhe}".strip()) from None
                feitas.append(nome)
                log(f"migracoes: {nome} aplicada em {int((time.monotonic() - t0) * 1000)} ms")
        finally:
            try:
                conn.execute("SELECT pg_advisory_unlock(%s)", (TRAVA,))
            except psycopg.Error:
                pass
    if not so_listar:
        log(f"migracoes: {len(feitas)} aplicada(s) agora, {len(lista) - len(feitas)} já estavam no banco")
    return feitas


def na_subida(log=print):
    """Chamado pelo gunicorn antes de abrir a porta. Guarda o resultado em ESTADO e repassa a falha."""
    if os.environ.get("MIGRAR_NA_SUBIDA", "1").strip() == "0":
        log("migracoes: desligadas na subida (MIGRAR_NA_SUBIDA=0)")
        ESTADO.clear(); ESTADO.update(situacao="desligadas")
        return []
    try:
        feitas = aplicar(log=log, conectar=conexao_como_o_app)
    except MigracaoFalhou as e:
        ESTADO.clear(); ESTADO.update(situacao="falhou", erro=str(e)[:300], tentativa_em=time.monotonic())
        raise
    except Exception as e:  # erro inesperado do próprio migrador: registra o tipo, nunca a mensagem
        ESTADO.clear(); ESTADO.update(situacao="falhou", erro=f"erro inesperado no migrador: {type(e).__name__}", tentativa_em=time.monotonic())
        raise MigracaoFalhou(ESTADO["erro"]) from None
    ESTADO.clear(); ESTADO.update(situacao="ok", aplicadas_agora=len(feitas))
    return feitas


def tentar_de_novo_se_falhou(log=print, intervalo=60):
    """Chamado a cada pedido: se a migração da subida falhou, tenta de novo no máximo uma vez por `intervalo` segundos.
    Corrige sozinho falhas passageiras da subida (rede ou banco ainda não prontos). Nunca levanta exceção."""
    if ESTADO.get("situacao") != "falhou" or time.monotonic() - ESTADO.get("tentativa_em", 0) < intervalo:
        return
    try:
        na_subida(log=log)
    except Exception:
        pass


if __name__ == "__main__":
    try:
        r = aplicar(so_listar="--pendentes" in sys.argv[1:])
        if "--pendentes" in sys.argv[1:]:
            print("pendentes: " + (", ".join(r) if r else "nenhuma"))
    except MigracaoFalhou as e:
        print(f"migracoes: ERRO: {e}", file=sys.stderr)
        sys.exit(1)

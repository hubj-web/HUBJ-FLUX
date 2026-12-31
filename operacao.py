# -*- coding: utf-8 -*-
"""Operação em produção: ambiente (dev × produção), versão visível, /saude, modo manutenção, registro de erros e cabeçalhos HTTPS.
Nada aqui lê ou grava dado financeiro."""
import os
import uuid

from flask import g, jsonify, render_template, request

def ambiente_atual():
    """"producao" ou "dev". Sem a variável, vale dev: o erro seguro é mostrar a faixa de teste, nunca esconder."""
    return "producao" if os.environ.get("AMBIENTE", "dev").strip().lower() == "producao" else "dev"


_SHA = (os.environ.get("RAILWAY_GIT_COMMIT_SHA") or os.environ.get("SOURCE_COMMIT") or os.environ.get("APP_VERSAO") or "").strip()
VERSAO = _SHA[:7] or "local"
RAMO = os.environ.get("RAILWAY_GIT_BRANCH") or ""


def em_producao():
    return ambiente_atual() == "producao"


def em_manutencao():
    return os.environ.get("MANUTENCAO", "").strip().lower() in ("1", "true", "sim", "on")


def validar_producao(config):
    """Produção só sobe com HTTPS e segredo de verdade. Falha alto, no boot, em vez de rodar insegura."""
    if not em_producao():
        return
    erros = []
    if not config.APP_BASE_URL.startswith("https://"):
        erros.append("APP_BASE_URL precisa começar com https://")
    if len(config.SESSION_SECRET_KEY) < 32 or config.SESSION_SECRET_KEY in ("d", "dev", "teste", "changeme"):
        erros.append("SESSION_SECRET_KEY precisa ter pelo menos 32 caracteres e ser exclusiva da produção")
    if erros:
        raise RuntimeError("Configuração de produção insegura: " + "; ".join(erros))


def registrar_erro(app, e):
    """Registra o erro com um código que a pessoa pode informar ao suporte. Não grava dado financeiro, só rota/usuário/organização."""
    codigo = uuid.uuid4().hex[:8].upper()
    u = g.get("usuario_atual") or {}
    app.logger.error("erro_id=%s ambiente=%s versao=%s metodo=%s rota=%s usuario=%s org=%s",
                     codigo, ambiente_atual(), VERSAO, request.method, request.path, u.get("id"), u.get("organizacao_id"),
                     exc_info=getattr(e, "original_exception", None) or e)
    return codigo


def init_app(app):
    from config import Config
    import logs_seguros
    logs_seguros.instalar()
    validar_producao(Config)

    @app.before_request
    def _migracoes_que_falharam():
        if request.path.startswith("/static"):
            return
        import migrar
        migrar.tentar_de_novo_se_falhou(log=app.logger.info)

    @app.before_request
    def _manutencao():
        if em_manutencao() and request.path != "/saude" and not request.path.startswith("/static"):
            r = render_template("manutencao.html"), 503
            return r[0], 503, {"Retry-After": "1800"}

    @app.route("/saude")
    def saude():
        import db
        try:
            db.query_one("SELECT 1 AS ok")
            banco = "ok"
        except Exception:
            banco = "falhou"
        import migrar
        mig = migrar.ESTADO.get("situacao", "nao_rodou")
        saudavel = banco == "ok" and mig != "falhou"
        corpo = {"status": "ok" if saudavel else "falhou", "ambiente": ambiente_atual(), "versao": VERSAO, "ramo": RAMO,
                 "banco": banco, "manutencao": em_manutencao(), "migracoes": mig}
        if mig == "falhou":
            corpo["migracoes_erro"] = migrar.ESTADO.get("erro", "")
        return jsonify(corpo), (200 if saudavel else 503)

    @app.route("/saude/migracoes")
    def saude_migracoes():
        """Sempre 200: só o estado das migrações da subida (para conferir de fora sem login). Nenhum dado do banco."""
        import migrar
        import db
        try:
            db.query_one("SELECT 1 AS ok")
            banco = "ok"
        except Exception as e:
            banco = "falhou: " + migrar._motivo_conexao(e)
        # diagnóstico sem expor a conexão: só comparações e formato
        import hashlib
        from urllib.parse import urlsplit, parse_qs
        from config import Config
        env_url = os.environ.get("DATABASE_URL", "")
        try:
            partes = urlsplit(env_url)
            q = parse_qs(partes.query)
            formato = {"esquema": partes.scheme, "sslmode_na_url": (q.get("sslmode") or [""])[0], "varios_hosts": "," in (partes.netloc.split("@")[-1]),
                       "host_hash": hashlib.sha256((partes.hostname or "").encode()).hexdigest()[:8]}
        except Exception:
            formato = {"esquema": "ilegivel"}
        import psycopg
        from psycopg.rows import dict_row
        def _tenta(**kw):
            try:
                c = psycopg.connect(env_url, **kw)
                return c, "ok"
            except Exception as e:
                return None, "falhou: " + migrar._motivo_conexao(e)
        testes = {}
        ca, testes["A_migrador_sozinho"] = _tenta(sslmode="require", autocommit=True)
        if ca: ca.close()
        cb, testes["B_como_db_py"] = _tenta(sslmode="require", row_factory=dict_row)
        cd, testes["D_migrador_com_B_aberta"] = _tenta(sslmode="require", autocommit=True)
        if cd: cd.close()
        if cb: cb.close()
        cc, testes["C_db_py_com_autocommit"] = _tenta(sslmode="require", row_factory=dict_row, autocommit=True)
        if cc: cc.close()
        ce, testes["E_sem_sslmode"] = _tenta(autocommit=True)
        if ce:
            testes["E_sem_sslmode"] += " ssl=" + str(bool(ce.pgconn.ssl_in_use)); ce.close()
        try:
            testes["libpq"] = psycopg.pq.version(); testes["psycopg"] = psycopg.__version__
        except Exception:
            pass
        conexao_migrador = testes
        corpo = {"versao": VERSAO, "banco_agora": banco, "migracoes": migrar.ESTADO.get("situacao", "nao_rodou"),
                 "diag": {"url_igual_config": env_url == Config.DATABASE_URL, "conexao_migrador_agora": conexao_migrador, **formato}}
        if corpo["migracoes"] == "falhou":
            corpo["migracoes_erro"] = migrar.ESTADO.get("erro", "")
        return jsonify(corpo), 200

    @app.after_request
    def _cabecalhos(resp):
        resp.headers.setdefault("X-Content-Type-Options", "nosniff")
        resp.headers.setdefault("Referrer-Policy", "same-origin")
        if em_producao():
            resp.headers.setdefault("Strict-Transport-Security", "max-age=31536000; includeSubDomains")
            resp.headers.setdefault("X-Frame-Options", "SAMEORIGIN")
        else:
            resp.headers.setdefault("X-Robots-Tag", "noindex, nofollow")
        return resp

    @app.context_processor
    def _ambiente():
        return {"ambiente": ambiente_atual(), "versao_app": VERSAO}

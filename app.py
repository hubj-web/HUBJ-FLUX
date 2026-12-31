# -*- coding: utf-8 -*-
from datetime import date, timedelta
from zoneinfo import ZoneInfo
from urllib.parse import urlparse

import psycopg
from flask import Flask, flash, g, redirect, render_template, request, url_for

from config import Config
import db
from auth import auth_bp, init_oauth
from inicio import inicio_bp
from admin import admin_bp
from lancamentos import lanc_bp
from importacao_extrato import impext_bp
from reclassificar import reclass_bp
from lote import lote_bp
from meus_dados import meus_dados_bp
from exclusao import exclusao_bp
from aceite import aceite_bp
from convites import convite_bp
from cartao import cartao_bp
from planejamento import plan_bp
from controle import controle_bp
from configuracoes import config_bp
from metas import metas_bp
from compras import compras_bp
from listas import listas_bp
from relatorios import relatorios_bp
from setup import setup_bp
from mais import mais_bp
from alertas import alertas_bp
from mensal import mensal_bp
from empresas import empresas_bp
from folha_rotas import folha_bp
from espacos import espacos_bp
from contas import contas_bp
from transferencias import transf_bp
from financeiro import fin_bp
from categorizacao import categ_bp
from consolidado import consol_bp
from trilha import trilha_bp
from mentor import mentor_bp
import modulos
import vocab
import ia
import nav_catalogo
import operacao


def fmt_brl(v):
    """Formata número no padrão brasileiro: 14000.0 -> '14.000,00'."""
    if v is None or v == "":
        return ""
    try:
        v = float(v)
    except (TypeError, ValueError):
        return str(v)
    return f"{v:,.2f}".replace(",", "X").replace(".", ",").replace("X", ".")


MESES_ABREV = ["jan", "fev", "mar", "abr", "mai", "jun", "jul", "ago", "set", "out", "nov", "dez"]


def fmt_mes(mes):
    """'2026-02' -> 'fev/2026'."""
    try:
        return f"{MESES_ABREV[int(mes[5:7]) - 1]}/{mes[:4]}"
    except Exception:
        return mes or ""


def calc_idade(data_nasc):
    """Idade em anos a partir da data de nascimento (None se não informada)."""
    if not data_nasc:
        return None
    hoje = date.today()
    return hoje.year - data_nasc.year - ((hoje.month, hoje.day) < (data_nasc.month, data_nasc.day))


def fmt_datahora(dt):
    """Data/hora no fuso de Brasília, ex: 05/09 14:30."""
    if not dt:
        return ""
    try:
        return dt.astimezone(ZoneInfo("America/Sao_Paulo")).strftime("%d/%m %H:%M")
    except Exception:
        return dt.strftime("%d/%m %H:%M")


def create_app():
    app = Flask(__name__)
    app.secret_key = Config.SESSION_SECRET_KEY
    app.config.update(
        SESSION_COOKIE_HTTPONLY=True,
        SESSION_COOKIE_SAMESITE="Lax",
        SESSION_COOKIE_SECURE=Config.APP_BASE_URL.startswith("https"),
        PERMANENT_SESSION_LIFETIME=timedelta(days=7),
        MAX_CONTENT_LENGTH=10 * 1024 * 1024,
    )
    app.jinja_env.filters["brl"] = fmt_brl
    app.jinja_env.filters["idade"] = calc_idade
    app.jinja_env.filters["mes_label"] = fmt_mes
    app.jinja_env.filters["md_simples"] = ia.md_simples
    app.jinja_env.filters["datahora"] = fmt_datahora

    init_oauth(app)

    app.register_blueprint(auth_bp)
    app.register_blueprint(inicio_bp)
    app.register_blueprint(admin_bp)
    app.register_blueprint(lanc_bp)
    app.register_blueprint(impext_bp)
    app.register_blueprint(reclass_bp)
    app.register_blueprint(lote_bp)
    app.register_blueprint(meus_dados_bp)
    app.register_blueprint(exclusao_bp)
    app.register_blueprint(aceite_bp)
    app.register_blueprint(convite_bp)
    app.register_blueprint(cartao_bp)
    app.register_blueprint(plan_bp)
    app.register_blueprint(controle_bp)
    app.register_blueprint(config_bp)
    app.register_blueprint(metas_bp)
    app.register_blueprint(compras_bp)
    app.register_blueprint(listas_bp)
    app.register_blueprint(relatorios_bp)
    app.register_blueprint(setup_bp)
    app.register_blueprint(mais_bp)
    app.register_blueprint(alertas_bp)
    app.register_blueprint(mensal_bp)
    app.register_blueprint(empresas_bp)
    app.register_blueprint(folha_bp)
    app.register_blueprint(espacos_bp)
    app.register_blueprint(contas_bp)
    app.register_blueprint(transf_bp)
    app.register_blueprint(fin_bp)
    app.register_blueprint(categ_bp)
    app.register_blueprint(consol_bp)
    app.register_blueprint(trilha_bp)
    app.register_blueprint(mentor_bp)

    app.teardown_appcontext(db.close_conn)
    operacao.init_app(app)

    # ---------- erros que a pessoa vê: sempre em português, com saída clara ----------
    def _pagina_erro(codigo, titulo, texto):
        return render_template("erro.html", codigo=codigo, titulo=titulo, texto=texto), codigo

    @app.errorhandler(403)
    def _erro_403(e):
        texto = "Esta área é só para quem administra a conta. Se você acha que deveria ter acesso, fale com a pessoa que te convidou."
        if getattr(e, "description", "") and ("específica de uma organização" in e.description or "não está liberado" in e.description):
            texto = e.description
        if "não está liberado" in texto:
            import perfis
            grupo = perfis.grupo_do_caminho(request.path) or ""
            return render_template("erro.html", codigo=403, titulo="Este recurso ainda não está liberado", texto=texto,
                                   extra_url=url_for("mentor.liberacao", grupo=grupo), extra_rotulo="Pedir ao administrador"), 403
        return _pagina_erro(403, "Você não tem acesso a esta tela" if "liberado" not in texto else "Este recurso ainda não está liberado", texto)

    @app.errorhandler(404)
    def _erro_404(e):
        return _pagina_erro(404, "Não encontramos esta página", "O endereço pode estar errado ou a página não existe mais.")

    @app.errorhandler(405)
    def _erro_405(e):
        return _pagina_erro(405, "Esta página não abre desse jeito", "Para usar esta função, volte ao início e toque nos botões do aplicativo.")

    @app.errorhandler(413)
    def _erro_413(e):
        return _pagina_erro(413, "O arquivo é grande demais", "O limite é de 10 MB por arquivo. Escolha um arquivo menor e tente de novo.")

    @app.errorhandler(500)
    def _erro_500(e):
        cod = operacao.registrar_erro(app, e)
        return _pagina_erro(500, "Algo deu errado do nosso lado", f"(Código do erro: {cod}) Não foi culpa sua. Volte ao início e tente de novo. Se o problema continuar, avise quem organiza o teste e diga o que você estava fazendo.")

    def _volta_com_aviso(e, aviso):
        """Volta para a tela de onde a pessoa veio (só se for do próprio app), com um aviso simples."""
        app.logger.warning("%s (%s)", aviso, type(e).__name__)  # só o tipo: a mensagem do banco traz os valores da linha
        try:
            db.get_conn().rollback()
        except Exception:
            pass
        flash(aviso, "erro")
        origem = request.referrer or ""
        return redirect(origem if origem and urlparse(origem).netloc == request.host else url_for("inicio.index"))

    @app.errorhandler(psycopg.errors.DataError)
    def _erro_dados(e):
        """Número grande demais, texto comprido demais etc."""
        return _volta_com_aviso(e, "Algum valor está grande demais ou num formato que o app não aceita. Confira os números e tente de novo.")

    @app.errorhandler(psycopg.errors.UniqueViolation)
    def _erro_repetido(e):
        """Já existe um cadastro igual (por exemplo, uma categoria com o mesmo nome)."""
        return _volta_com_aviso(e, "Já existe um cadastro com esse nome. Use outro nome ou edite o que já existe.")

    @app.errorhandler(psycopg.errors.ForeignKeyViolation)
    def _erro_em_uso(e):
        """Tentou apagar algo que ainda está sendo usado em outro lugar."""
        return _volta_com_aviso(e, "Este item está sendo usado em outros lugares e não pode ser apagado. Se não quer mais usá-lo, desative-o.")

    @app.context_processor
    def contexto_global():
        """Disponibiliza em todas as telas: atalhos da barra de baixo (escolha do
        usuário > padrão do admin > padrão do sistema) e o nº de alertas não lidos.
        Qualquer falha cai no padrão - a barra nunca pode derrubar uma tela."""
        usuario = g.get("usuario_atual")
        if not usuario or not usuario.get("organizacao_id"):
            return {}
        try:
            prefs = db.buscar_preferencias(usuario["organizacao_id"])
            chaves = nav_catalogo.resolver_chaves(usuario, prefs)
            modulo_empresa = bool(prefs and prefs.get("modulo_empresa"))
            empresas_org = db.listar_empresas(usuario["organizacao_id"]) if modulo_empresa else []
            nao_lidas = db.contar_nao_lidas(usuario["id"])
            espacos_usuario = db.listar_espacos_do_usuario(usuario["id"])
        except Exception:
            try:
                db.get_conn().rollback()
            except Exception:
                pass
            chaves, nao_lidas, modulo_empresa, empresas_org, espacos_usuario = list(nav_catalogo.PADRAO), 0, False, [], []
        import perfis
        _ac = g.get("perfil_acesso") or {"perfil": "completo", "telas": []}
        tela_ok = lambda grupo: perfis.pode_ver(usuario["papel"], _ac["perfil"], _ac["telas"], grupo)
        chaves = nav_catalogo.permitidos(chaves, tela_ok) or nav_catalogo.permitidos(list(nav_catalogo.PADRAO), tela_ok)
        itens = []
        for chave in chaves:
            icone, rotulo, endpoint, prefixos = nav_catalogo.CATALOGO[chave]
            itens.append({
                "chave": chave, "icone": icone, "rotulo": rotulo, "url": url_for(endpoint),
                "ativo": any(request.path.startswith(p) for p in prefixos),
            })
        try:
            import mentor_db
            _mp = mentor_db.preferencias(usuario["id"])
        except Exception:  # antes da migração do Mentor: ele simplesmente não aparece
            try:
                db.get_conn().rollback()
            except Exception:
                pass
            _mp = {"ativo": False, "boas_vindas_ok": True}
        espaco_atual = next((e for e in espacos_usuario if e["id"] == usuario["organizacao_id"]), None)
        tipo_espaco = espaco_atual["tipo"] if espaco_atual else "familia"
        try:
            modulos_ativos = modulos.mapa_modulos(usuario["organizacao_id"], tipo_espaco)
        except Exception:  # antes da migração dos módulos: o que sempre existiu continua valendo
            try:
                db.get_conn().rollback()
            except Exception:
                pass
            modulos_ativos = modulos.padroes(tipo_espaco)
        pode_pedir_tela = bool(perfis.bloqueadas(usuario["papel"], _ac["perfil"], _ac["telas"], tipo_espaco, modulos_ativos))
        return {"pode_pedir_tela": pode_pedir_tela, "modulos": modulos_ativos, "vocab": vocab.para(tipo_espaco), "tipo_espaco": tipo_espaco, "nav_atalhos": itens, "alertas_nao_lidas": nao_lidas, "modulo_empresa": modulo_empresa, "empresas_org": empresas_org,
                "espacos_usuario": espacos_usuario, "espaco_atual": espaco_atual,
                "tela_ok": tela_ok, "mentor_ativo": _mp["ativo"], "mentor_boas_vindas": _mp["ativo"] and not _mp["boas_vindas_ok"]}
    return app


app = create_app()

if __name__ == "__main__":
    app.run(host="0.0.0.0", port=5000, debug=True)

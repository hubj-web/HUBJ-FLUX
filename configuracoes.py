# -*- coding: utf-8 -*-
import re
from datetime import datetime
from flask import Blueprint, abort, make_response, render_template, request, redirect, url_for, flash, g

import db
import auditoria
import convites
import foto as foto_mod
import perfis
import empresa as empresa_mod
import email_service
from validacao import PAPEIS_CONVIDAVEIS, email_valido
from auth import login_required, requer_organizacao, requer_papel

config_bp = Blueprint("config", __name__, url_prefix="/configuracoes")

AVATARES = ["🙂", "😎", "👨", "👩", "🧔", "👴", "👵", "🧑", "👦", "👧", "🧒", "👶",
            "🦸", "🦊", "🐶", "🐱", "🐼", "⚽", "🎮", "🎨", "🎸", "🚀"]


def _avatar():
    escolhido = request.form.get("avatar")
    return escolhido if escolhido in AVATARES else None


def _guardar_foto(pessoa_id, org_id):
    """Trata a foto enviada junto do formulário (ou o pedido de remover). Devolve um aviso de erro ou None."""
    if request.form.get("remover_foto") == "on":
        db.remover_foto_pessoa(pessoa_id, org_id)
    arq = request.files.get("foto")
    if not arq or not arq.filename:
        return None
    try:
        db.salvar_foto_pessoa(pessoa_id, org_id, foto_mod.reduzir(arq.read(foto_mod.LIMITE_ENVIO + 1)))
    except foto_mod.ErroFoto as e:
        return str(e)
    return None


def _data_nasc():
    texto = (request.form.get("data_nascimento") or "").strip()
    try:
        return datetime.strptime(texto, "%Y-%m-%d").date() if texto else None
    except ValueError:
        return None


@config_bp.route("/")
@login_required
@requer_organizacao
@requer_papel("super_admin", "admin_cliente")
def index():
    return render_template("configuracoes.html")


# ---------- Categorias ----------

@config_bp.route("/categorias")
@login_required
@requer_organizacao
@requer_papel("super_admin", "admin_cliente")
def categorias():
    org_id = g.usuario_atual["organizacao_id"]
    return render_template("config_categorias.html", categorias=db.listar_categorias_todas(org_id))


@config_bp.route("/categorias/nova", methods=["POST"])
@login_required
@requer_organizacao
@requer_papel("super_admin", "admin_cliente")
def nova_categoria():
    org_id = g.usuario_atual["organizacao_id"]
    nome = request.form.get("nome", "").strip()
    descricao = request.form.get("descricao", "").strip()
    tipo = request.form.get("tipo", "despesa")
    palavras_chave = request.form.get("palavras_chave", "").strip() or None
    if not nome:
        flash("Informe o nome da categoria.", "erro")
        return redirect(url_for("config.categorias"))
    db.criar_categoria(org_id, nome, descricao, tipo, palavras_chave)
    flash(f"Categoria \"{nome}\" criada.", "ok")
    return redirect(url_for("config.categorias"))


@config_bp.route("/categorias/<int:cat_id>/salvar", methods=["POST"])
@login_required
@requer_organizacao
@requer_papel("super_admin", "admin_cliente")
def salvar_categoria(cat_id):
    org_id = g.usuario_atual["organizacao_id"]
    db.atualizar_categoria(
        cat_id, org_id, request.form.get("nome", "").strip(), request.form.get("descricao", "").strip(),
        request.form.get("tipo", "despesa"), request.form.get("palavras_chave", "").strip() or None,
        request.form.get("ativa") == "on",
    )
    flash("Categoria atualizada.", "ok")
    return redirect(url_for("config.categorias"))


@config_bp.route("/categorias/<int:cat_id>/excluir", methods=["POST"])
@login_required
@requer_organizacao
@requer_papel("super_admin", "admin_cliente")
def excluir_categoria(cat_id):
    org_id = g.usuario_atual["organizacao_id"]
    try:
        db.excluir_categoria(cat_id, org_id)
        flash("Categoria excluída.", "ok")
    except Exception:
        flash("Não foi possível excluir - essa categoria já tem lançamentos associados. "
              "Use \"desativar\" em vez de excluir.", "erro")
    return redirect(url_for("config.categorias"))


# ---------- Formas de pagamento ----------

@config_bp.route("/formas-pagamento")
@login_required
@requer_organizacao
@requer_papel("super_admin", "admin_cliente")
def formas_pagamento():
    org_id = g.usuario_atual["organizacao_id"]
    return render_template("config_formas_pagamento.html", formas=db.listar_formas_pagamento_todas(org_id))


@config_bp.route("/formas-pagamento/nova", methods=["POST"])
@login_required
@requer_organizacao
@requer_papel("super_admin", "admin_cliente")
def nova_forma_pagamento():
    org_id = g.usuario_atual["organizacao_id"]
    nome = request.form.get("nome", "").strip()
    aplica_a = request.form.get("aplica_a", "ambos")
    permite_parcelamento = request.form.get("permite_parcelamento") == "on"
    if not nome:
        flash("Informe o nome da forma de pagamento.", "erro")
        return redirect(url_for("config.formas_pagamento"))
    db.criar_forma_pagamento(org_id, nome, aplica_a, permite_parcelamento)
    flash(f"Forma de pagamento \"{nome}\" criada.", "ok")
    return redirect(url_for("config.formas_pagamento"))


@config_bp.route("/formas-pagamento/<int:fp_id>/salvar", methods=["POST"])
@login_required
@requer_organizacao
@requer_papel("super_admin", "admin_cliente")
def salvar_forma_pagamento(fp_id):
    org_id = g.usuario_atual["organizacao_id"]
    db.atualizar_forma_pagamento(
        fp_id, org_id, request.form.get("nome", "").strip(), request.form.get("aplica_a", "ambos"),
        request.form.get("permite_parcelamento") == "on", request.form.get("ativa") == "on",
    )
    flash("Forma de pagamento atualizada.", "ok")
    return redirect(url_for("config.formas_pagamento"))


@config_bp.route("/formas-pagamento/<int:fp_id>/excluir", methods=["POST"])
@login_required
@requer_organizacao
@requer_papel("super_admin", "admin_cliente")
def excluir_forma_pagamento(fp_id):
    org_id = g.usuario_atual["organizacao_id"]
    try:
        db.excluir_forma_pagamento(fp_id, org_id)
        flash("Forma de pagamento excluída.", "ok")
    except Exception:
        flash("Não foi possível excluir - já tem lançamentos associados. Use \"desativar\".", "erro")
    return redirect(url_for("config.formas_pagamento"))


# ---------- Cartões ----------

# ---------- Contas Bancárias ----------

def _agencia_conta():
    """Agência e número da conta digitados: só números, letra X e hífen/ponto; vazio vira None. Devolve (agencia, conta, erro)."""
    saida = []
    for campo, rotulo, limite in (("agencia", "agência", 20), ("numero_conta", "conta", 30)):
        v = (request.form.get(campo) or "").strip()
        if v and (len(v) > limite or not re.fullmatch(r"[0-9xX.\-/ ]+", v)):
            return None, None, f"Confira o número da {rotulo}: use só números (pode ter hífen ou o dígito X)."
        saida.append(v or None)
    return saida[0], saida[1], None


@config_bp.route("/contas")
@login_required
@requer_organizacao
@requer_papel("super_admin", "admin_cliente")
def contas():
    org_id = g.usuario_atual["organizacao_id"]
    contas = db.listar_contas_bancarias(org_id, apenas_ativas=False)
    for c in contas:
        c["saldo_atual"] = db.saldo_atual_conta(c["id"], org_id)
    return render_template("config_contas.html", contas=contas, conta_padrao_id=db.conta_padrao(g.usuario_atual["id"], org_id))


@config_bp.route("/contas/<int:conta_id>/padrao", methods=["POST"])
@login_required
@requer_organizacao
def conta_padrao(conta_id):
    """Cada pessoa escolhe a SUA conta padrão: ela já vem marcada ao lançar. Qualquer perfil pode (é só dela)."""
    u = g.usuario_atual
    ok = db.definir_conta_padrao(u["id"], u["organizacao_id"], conta_id)
    flash("Pronto: esta é a sua conta padrão. Ela já vem marcada ao lançar." if ok else "Não foi possível definir essa conta como padrão.", "ok" if ok else "erro")
    return redirect(url_for("config.contas") if u["papel"] != "membro" else url_for("lanc.novo"))


@config_bp.route("/contas/nova", methods=["POST"])
@login_required
@requer_organizacao
@requer_papel("super_admin", "admin_cliente")
def nova_conta():
    org_id = g.usuario_atual["organizacao_id"]
    nome = request.form.get("nome", "").strip()
    tipo = request.form.get("tipo", "corrente")
    saldo_inicial_str = (request.form.get("saldo_inicial") or "0").replace(".", "").replace(",", ".")
    if not nome:
        flash("Informe o nome da conta.", "erro")
        return redirect(url_for("config.contas"))
    try:
        saldo_inicial = float(saldo_inicial_str)
    except ValueError:
        saldo_inicial = 0
    agencia, numero_conta, erro = _agencia_conta()
    if erro:
        flash(erro, "erro")
        return redirect(url_for("config.contas"))
    db.criar_conta_bancaria(org_id, nome, tipo, saldo_inicial, guardado=(request.form.get("guardado") == "on" or (tipo in ("poupanca", "investimento") and "guardado_enviado" not in request.form)), dono_empresa_id=empresa_mod.destino_valido(request.form.get("dono_empresa_id"), db.empresas_ids(org_id)), agencia=agencia, numero_conta=numero_conta)
    flash(f"Conta \"{nome}\" criada.", "ok")
    return redirect(url_for("config.contas"))


@config_bp.route("/contas/<int:conta_id>/salvar", methods=["POST"])
@login_required
@requer_organizacao
@requer_papel("super_admin", "admin_cliente")
def salvar_conta(conta_id):
    org_id = g.usuario_atual["organizacao_id"]
    saldo_inicial_str = (request.form.get("saldo_inicial") or "0").replace(".", "").replace(",", ".")
    try:
        saldo_inicial = float(saldo_inicial_str)
    except ValueError:
        saldo_inicial = 0
    agencia, numero_conta, erro = _agencia_conta()
    if erro:
        flash(erro, "erro")
        return redirect(url_for("config.contas"))
    db.atualizar_conta_bancaria(
        conta_id, org_id, request.form.get("nome", "").strip(), request.form.get("tipo", "corrente"),
        saldo_inicial, request.form.get("ativa") == "on", dono_empresa_id=empresa_mod.destino_valido(request.form.get("dono_empresa_id"), db.empresas_ids(org_id)),
        agencia=agencia, numero_conta=numero_conta, guardado=request.form.get("guardado") == "on")
    flash("Conta atualizada.", "ok")
    return redirect(url_for("config.contas"))


@config_bp.route("/contas/<int:conta_id>/excluir", methods=["POST"])
@login_required
@requer_organizacao
@requer_papel("super_admin", "admin_cliente")
def excluir_conta(conta_id):
    org_id = g.usuario_atual["organizacao_id"]
    try:
        db.excluir_conta_bancaria(conta_id, org_id)
        flash("Conta excluída.", "ok")
    except Exception:
        flash("Não foi possível excluir - essa conta já tem lançamentos associados. Use \"desativar\".", "erro")
    return redirect(url_for("config.contas"))


@config_bp.route("/cartoes")
@login_required
@requer_organizacao
@requer_papel("super_admin", "admin_cliente")
def cartoes():
    org_id = g.usuario_atual["organizacao_id"]
    return render_template("config_cartoes.html", cartoes=db.listar_cartoes_todos(org_id),
                            pessoas=db.listar_pessoas_todas(org_id))


def _limite_br(texto):
    """Aceita 5000, 5000,00, 5.000,00 e 5000.00. Devolve (valor|None, erro)."""
    s = (texto or "").strip().replace("R$", "").replace(" ", "")
    if not s:
        return None, False
    if "," in s:
        s = s.replace(".", "").replace(",", ".")
    elif s.count(".") == 1 and len(s.rsplit(".", 1)[1]) == 3 and s.rsplit(".", 1)[0].isdigit():
        s = s.replace(".", "")  # 5.000 = cinco mil
    try:
        v = float(s)
    except ValueError:
        return None, True
    return (v, False) if v >= 0 else (None, True)


@config_bp.route("/cartoes/novo", methods=["POST"])
@login_required
@requer_organizacao
@requer_papel("super_admin", "admin_cliente")
def novo_cartao():
    org_id = g.usuario_atual["organizacao_id"]
    nome = request.form.get("nome", "").strip()
    if not nome:
        flash("Informe o nome do cartão.", "erro")
        return redirect(url_for("config.cartoes"))
    limite, erro_lim = _limite_br(request.form.get("limite_total"))
    if erro_lim:
        flash("O limite precisa ser um valor, por exemplo 5000,00.", "erro")
        return redirect(url_for("config.cartoes"))
    db.criar_cartao_manual(
        org_id, nome, limite,
        request.form.get("dia_fechamento") or None, request.form.get("dia_vencimento") or None,
        request.form.get("pessoa_id") or None, dono_empresa_id=empresa_mod.destino_valido(request.form.get("dono_empresa_id"), db.empresas_ids(org_id)))
    flash(f"Cartão \"{nome}\" criado.", "ok")
    return redirect(url_for("config.cartoes"))


@config_bp.route("/cartoes/<int:cartao_id>/salvar", methods=["POST"])
@login_required
@requer_organizacao
@requer_papel("super_admin", "admin_cliente")
def salvar_cartao(cartao_id):
    org_id = g.usuario_atual["organizacao_id"]
    limite, erro_lim = _limite_br(request.form.get("limite_total"))
    if erro_lim:
        flash("O limite precisa ser um valor, por exemplo 5000,00. Nada foi alterado.", "erro")
        return redirect(url_for("config.cartoes"))
    db.atualizar_cartao(
        cartao_id, org_id, request.form.get("nome", "").strip(), limite,
        request.form.get("dia_fechamento") or None, request.form.get("dia_vencimento") or None,
        request.form.get("ativo") == "on", request.form.get("pessoa_id") or None, dono_empresa_id=empresa_mod.destino_valido(request.form.get("dono_empresa_id"), db.empresas_ids(org_id)))
    flash("Cartão atualizado.", "ok")
    return redirect(url_for("config.cartoes"))


@config_bp.route("/cartoes/<int:cartao_id>/excluir", methods=["POST"])
@login_required
@requer_organizacao
@requer_papel("super_admin", "admin_cliente")
def excluir_cartao(cartao_id):
    org_id = g.usuario_atual["organizacao_id"]
    try:
        db.excluir_cartao(cartao_id, org_id)
        flash("Cartão excluído.", "ok")
    except Exception:
        flash("Não foi possível excluir - esse cartão já tem faturas importadas. Use \"desativar\".", "erro")
    return redirect(url_for("config.cartoes"))


# ---------- Pessoas ----------

@config_bp.route("/pessoas")
@login_required
@requer_organizacao
@requer_papel("super_admin", "admin_cliente")
def pessoas():
    org_id = g.usuario_atual["organizacao_id"]
    return render_template("config_pessoas.html", avatares=AVATARES, pessoas=db.listar_pessoas_todas(org_id),
                            usuarios=db.listar_usuarios_por_organizacao(org_id))


@config_bp.route("/pessoas/nova", methods=["POST"])
@login_required
@requer_organizacao
@requer_papel("super_admin", "admin_cliente")
def nova_pessoa():
    org_id = g.usuario_atual["organizacao_id"]
    nome = request.form.get("nome", "").strip()
    if not nome:
        flash("Informe o nome da pessoa.", "erro")
        return redirect(url_for("config.pessoas"))
    nova = db.criar_pessoa_manual(org_id, nome, request.form.get("usuario_id") or None, _avatar(), _data_nasc())
    erro_foto = _guardar_foto(nova["id"], org_id)
    flash(f"Pessoa \"{nome}\" cadastrada - já aparece no seletor de Lançamento.", "ok")
    if erro_foto:
        flash(f"A pessoa foi criada, mas a foto não: {erro_foto}", "erro")
    return redirect(url_for("config.pessoas"))


@config_bp.route("/pessoas/<int:pessoa_id>/salvar", methods=["POST"])
@login_required
@requer_organizacao
@requer_papel("super_admin", "admin_cliente")
def salvar_pessoa(pessoa_id):
    org_id = g.usuario_atual["organizacao_id"]
    db.atualizar_pessoa(
        pessoa_id, org_id, request.form.get("nome", "").strip(),
        request.form.get("usuario_id") or None, request.form.get("disponivel_lancamento") == "on", _avatar(), _data_nasc(),
    )
    erro_foto = _guardar_foto(pessoa_id, org_id)
    flash("Pessoa atualizada.", "ok")
    if erro_foto:
        flash(f"Os dados foram salvos, mas a foto não: {erro_foto}", "erro")
    return redirect(url_for("config.pessoas"))


@config_bp.route("/pessoas/<int:pessoa_id>/foto")
@login_required
@requer_organizacao
def foto_pessoa(pessoa_id):
    """A foto da pessoa, só para quem está no mesmo espaço."""
    f = db.buscar_foto_pessoa(pessoa_id, g.usuario_atual["organizacao_id"])
    if not f:
        abort(404)
    r = make_response(bytes(f["conteudo"]))
    r.headers["Content-Type"] = f["mimetype"]
    r.headers["Cache-Control"] = "private, max-age=3600"
    r.headers["X-Content-Type-Options"] = "nosniff"
    return r


@config_bp.route("/pessoas/<int:pessoa_id>/excluir", methods=["POST"])
@login_required
@requer_organizacao
@requer_papel("super_admin", "admin_cliente")
def excluir_pessoa(pessoa_id):
    org_id = g.usuario_atual["organizacao_id"]
    try:
        db.excluir_pessoa(pessoa_id, org_id)
        flash("Pessoa excluída.", "ok")
    except Exception:
        flash("Não foi possível excluir - essa pessoa já tem lançamentos associados.", "erro")
    return redirect(url_for("config.pessoas"))


# ---------- Usuários da organização ----------

@config_bp.route("/usuarios")
@login_required
@requer_organizacao
@requer_papel("super_admin", "admin_cliente")
def usuarios():
    org_id = g.usuario_atual["organizacao_id"]
    organizacao = db.buscar_organizacao(org_id)
    lista = db.listar_usuarios_por_organizacao(org_id)
    situacao = {u["id"]: convites.estado_do_usuario({"organizacao_id": org_id, "email": u["email"]})
                for u in lista if u["status"] == "pendente" and u["espaco_principal"]}
    return render_template("config_usuarios.html", grupos=perfis.GRUPOS, perfis=perfis.PERFIS,
                            usuarios=lista, organizacao=organizacao, convite_de=situacao)


@config_bp.route("/usuarios/<int:usuario_id>/reenviar-convite", methods=["POST"])
@login_required
@requer_organizacao
@requer_papel("super_admin", "admin_cliente")
def reenviar_convite(usuario_id):
    """Convite novo (7 dias) para quem ainda não entrou. O anterior deixa de valer."""
    org_id = g.usuario_atual["organizacao_id"]
    u = db.query_one("SELECT id, email, papel, status, organizacao_id FROM usuarios WHERE id = %s", (usuario_id,))
    if not u or u["organizacao_id"] != org_id or u["status"] != "pendente":
        flash("Só dá para reenviar o convite de quem ainda não entrou.", "erro")
        return redirect(url_for("config.usuarios"))
    token = convites.criar(org_id, u["email"], u["papel"], g.usuario_atual["id"])
    auditoria.registrar("convite_reenviado", f"usuario:{usuario_id}")
    if email_service.enviar_convite_membro(u["email"], db.buscar_organizacao(org_id)["nome"], token):
        flash(f"Novo convite enviado para {u['email']}.", "ok")
    else:
        flash(f"Convite renovado por 7 dias. {u['email']} já pode entrar com o Google (e-mail automático não configurado).", "ok")
    return redirect(url_for("config.usuarios"))


@config_bp.route("/usuarios/<int:usuario_id>/acesso", methods=["POST"])
@login_required
@requer_organizacao
@requer_papel("super_admin", "admin_cliente")
def definir_acesso(usuario_id):
    """O administrador escolhe o que cada membro enxerga: Essencial, Completo ou Personalizado."""
    org_id = g.usuario_atual["organizacao_id"]
    perfil, telas = perfis.normalizar(request.form.get("perfil"), request.form.getlist("telas"))
    if db.definir_perfil_acesso(usuario_id, org_id, perfil, telas):
        auditoria.registrar("perfil_alterado", f"usuario:{usuario_id}")
        flash(f"Acesso atualizado: {perfis.PERFIS[perfil][0]}.", "ok")
    else:
        flash("Não foi possível alterar o acesso desta pessoa. Só dá para ajustar quem é membro deste espaço.", "erro")
    return redirect(url_for("config.usuarios"))


@config_bp.route("/usuarios/convidar", methods=["POST"])
@login_required
@requer_organizacao
@requer_papel("super_admin", "admin_cliente")
def convidar_usuario():
    org_id = g.usuario_atual["organizacao_id"]
    email = request.form.get("email", "").strip().lower()
    papel = request.form.get("papel", "membro")
    if not email_valido(email):
        flash("Informe um e-mail válido (por exemplo, nome@exemplo.com).", "erro")
        return redirect(url_for("config.usuarios"))
    if papel not in PAPEIS_CONVIDAVEIS:
        flash("Escolha se a pessoa será Membro ou Admin do Cliente.", "erro")
        return redirect(url_for("config.usuarios"))
    organizacao = db.buscar_organizacao(org_id)
    atuais = db.contar_usuarios_ativos(org_id)
    if atuais >= organizacao["limite_usuarios"]:
        flash(f"Limite de {organizacao['limite_usuarios']} usuário(s) atingido para esta organização. "
              f"Fale com o Super Admin para aumentar.", "erro")
        return redirect(url_for("config.usuarios"))
    existente = db.buscar_usuario_por_email(email)
    if existente:
        # Uma pessoa que já tem acesso a outro espaço DO MESMO CLIENTE (por exemplo, a Família) pode ser convidada para este espaço.
        # De outro cliente, ou o Super Admin, nunca: o e-mail continua sendo de um só dono.
        if existente["papel"] != "super_admin" and db.usuario_no_mesmo_cliente(existente["id"], org_id):
            if any(u["id"] == existente["id"] for u in db.listar_usuarios_por_organizacao(org_id)):
                flash(f"{email} já tem acesso a este espaço.", "erro")
            else:
                db.conceder_acesso(existente["id"], org_id, papel)
                auditoria.registrar("acesso_concedido", f"usuario:{existente['id']}")
                flash(f"{email} agora também tem acesso a este espaço ({organizacao['nome']}).", "ok")
        else:
            flash(f"O e-mail {email} já está cadastrado no sistema.", "erro")
        return redirect(url_for("config.usuarios"))

    novo = db.convidar_usuario_organizacao(org_id, email, papel, g.usuario_atual["id"])
    auditoria.registrar("convite_criado", f"usuario:{novo['id']}" if novo else None)
    token = convites.criar(org_id, email, papel, g.usuario_atual["id"])
    if email_service.enviar_convite_membro(email, organizacao["nome"], token):
        flash(f"Convite enviado para {email}.", "ok")
    else:
        flash(f"{email} já pode fazer login com o Google (e-mail automático não configurado).", "ok")
    return redirect(url_for("config.usuarios"))


@config_bp.route("/usuarios/<int:usuario_id>/remover", methods=["POST"])
@login_required
@requer_organizacao
@requer_papel("super_admin", "admin_cliente")
def remover_usuario(usuario_id):
    org_id = g.usuario_atual["organizacao_id"]
    if usuario_id == g.usuario_atual["id"]:
        flash("Você não pode remover a si mesmo.", "erro")
        return redirect(url_for("config.usuarios"))
    db.remover_usuario_organizacao(usuario_id, org_id)
    auditoria.registrar("usuario_removido", f"usuario:{usuario_id}")
    flash("Usuário removido.", "ok")
    return redirect(url_for("config.usuarios"))


@config_bp.route("/usuarios/<int:usuario_id>/bloquear", methods=["POST"])
@login_required
@requer_organizacao
@requer_papel("super_admin", "admin_cliente")
def bloquear_usuario(usuario_id):
    org_id = g.usuario_atual["organizacao_id"]
    if usuario_id == g.usuario_atual["id"]:
        flash("Você não pode desativar a si mesmo.", "erro")
        return redirect(url_for("config.usuarios"))
    if not db.usuario_tem_espaco_principal(usuario_id, org_id):
        flash("Esta pessoa tem este espaço como acesso extra (a conta dela pertence a outro espaço). "
              "Para tirar o acesso dela daqui, use Excluir.", "erro")
        return redirect(url_for("config.usuarios"))
    db.bloquear_usuario_organizacao(usuario_id, org_id)
    auditoria.registrar("usuario_bloqueado", f"usuario:{usuario_id}")
    flash("Usuário desativado - o acesso dele fica bloqueado até você reativar.", "ok")
    return redirect(url_for("config.usuarios"))


@config_bp.route("/usuarios/<int:usuario_id>/reativar", methods=["POST"])
@login_required
@requer_organizacao
@requer_papel("super_admin", "admin_cliente")
def reativar_usuario(usuario_id):
    org_id = g.usuario_atual["organizacao_id"]
    if not db.usuario_tem_espaco_principal(usuario_id, org_id):
        flash("Esta pessoa tem este espaço como acesso extra: o bloqueio da conta é feito no espaço de origem dela.", "erro")
        return redirect(url_for("config.usuarios"))
    db.reativar_usuario_organizacao(usuario_id, org_id)
    auditoria.registrar("usuario_reativado", f"usuario:{usuario_id}")
    flash("Usuário reativado.", "ok")
    return redirect(url_for("config.usuarios"))



# ---------- Fornecedores do cartão (regras) ----------

def _dados_regra():
    padrao = request.form.get("padrao", "").strip().upper()
    nome = request.form.get("nome", "").strip() or padrao
    org_id = g.usuario_atual["organizacao_id"]
    define_destino, destino = empresa_mod.ler_destino_regra(request.form.get("destino"), db.empresas_ids(org_id))
    return padrao, nome, request.form.get("categoria_id") or None, define_destino, destino


@config_bp.route("/fornecedores")
@login_required
@requer_organizacao
@requer_papel("super_admin", "admin_cliente")
def fornecedores():
    org_id = g.usuario_atual["organizacao_id"]
    return render_template("config_fornecedores.html", regras=db.listar_regras_fornecedor(org_id),
                           categorias=db.listar_categorias(org_id, tipo="despesa"),
                           sugestoes=db.fornecedores_sem_categoria(org_id, 10),
                           prefill=request.args.get("padrao", ""))


@config_bp.route("/fornecedores/nova", methods=["POST"])
@login_required
@requer_organizacao
@requer_papel("super_admin", "admin_cliente")
def nova_regra_fornecedor():
    org_id = g.usuario_atual["organizacao_id"]
    padrao, nome, categoria_id, define_destino, destino = _dados_regra()
    if not padrao:
        flash("Informe o texto que aparece na fatura.", "erro")
        return redirect(url_for("config.fornecedores"))
    db.criar_regra_fornecedor(org_id, padrao, nome, categoria_id, define_destino, destino)
    n = db.aplicar_regra_fornecedor(org_id, padrao, nome, categoria_id, define_destino, destino)
    flash(f"Regra criada e aplicada em {n} compra(s) já importada(s). As próximas faturas também seguem a regra.", "ok")
    return redirect(url_for("config.fornecedores"))


@config_bp.route("/fornecedores/<int:regra_id>/salvar", methods=["POST"])
@login_required
@requer_organizacao
@requer_papel("super_admin", "admin_cliente")
def salvar_regra_fornecedor(regra_id):
    org_id = g.usuario_atual["organizacao_id"]
    padrao, nome, categoria_id, define_destino, destino = _dados_regra()
    if not padrao:
        flash("Informe o texto que aparece na fatura.", "erro")
        return redirect(url_for("config.fornecedores"))
    db.atualizar_regra_fornecedor(regra_id, org_id, padrao, nome, categoria_id, define_destino, destino)
    n = db.aplicar_regra_fornecedor(org_id, padrao, nome, categoria_id, define_destino, destino)
    flash(f"Regra atualizada e aplicada em {n} compra(s).", "ok")
    return redirect(url_for("config.fornecedores"))


@config_bp.route("/fornecedores/<int:regra_id>/excluir", methods=["POST"])
@login_required
@requer_organizacao
@requer_papel("super_admin", "admin_cliente")
def excluir_regra_fornecedor(regra_id):
    db.excluir_regra_fornecedor(regra_id, g.usuario_atual["organizacao_id"])
    flash("Regra excluída. As compras já ajustadas continuam como estão; as próximas faturas não usarão mais essa regra.", "ok")
    return redirect(url_for("config.fornecedores"))

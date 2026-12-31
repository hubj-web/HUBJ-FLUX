# -*- coding: utf-8 -*-
"""Exportação dos dados da organização (LGPD: portabilidade). Gera um .zip legível por pessoa, sem alterar nada.

Garantias (todas conferidas por teste):
- escopo: só a(s) organização(ões) pedida(s) (a do usuário + empresas do mesmo cliente de que ele é dono), nunca outra;
- cada tabela do banco ou é exportada, ou está em EXCLUIDAS com o motivo; cada coluna ou sai no CSV, ou está em `omitir` com o motivo;
- nunca sai e-mail de terceiros, token, google_sub, ids de usuário nem segredos;
- nomes resolvidos (conta, categoria, cartão, "para quem"...) em vez de números de código;
- a contagem e as somas de cada arquivo são conferidas contra o banco na MESMA fotografia (transação de leitura), e a exportação
  é interrompida se houver qualquer diferença;
- leitura somente: nada é gravado aqui (o registro em auditoria é feito pela rota, só com tipo/ator/alvo/hora)."""
import csv
import io
import json
import re
import unicodedata
import zipfile
from collections import OrderedDict, defaultdict
from datetime import date, datetime
from decimal import Decimal
from zoneinfo import ZoneInfo

import db

FUSO = ZoneInfo("America/Sao_Paulo")
LIMITE_ANEXOS_BYTES = 150 * 1024 * 1024
VERSAO_FORMATO = "1.0"


class ExportacaoDivergente(Exception):
    """A contagem ou a soma de um arquivo não bateu com o banco: a exportação não é entregue."""


# --------------------------------------------------------------------------- escopos
ORG = "t.organizacao_id = ANY(%(orgs)s)"
ORG_USUARIO = "t.organizacao_id = ANY(%(orgs)s) AND t.usuario_id = %(me)s"


def _filho(fk, pai):
    return f"t.{fk} IN (SELECT id FROM {pai} WHERE organizacao_id = ANY(%(orgs)s))"


_FATURAS = "t.cartao_id IN (SELECT id FROM cartoes WHERE organizacao_id = ANY(%(orgs)s))"
_LCARTAO = ("t.fatura_id IN (SELECT f.id FROM faturas f JOIN cartoes c ON c.id = f.cartao_id "
            "WHERE c.organizacao_id = ANY(%(orgs)s))")

# tipos de coluna: cod (número de código), txt, num, bool, data, dh (data e hora), din (dinheiro, entra na soma),
# dinx (dinheiro que não faz sentido somar), pct (3 casas), arr (lista), ref:<nome> (vira o nome), json:<chave>
OMITIR_ORG = {"organizacao_id": "identificado pela pasta do espaço"}


def T(tabela, arquivo, escopo, cols, omitir=None, ordem="t.id", soma_por=None, arquivo_bin=None):
    org = OMITIR_ORG if "t.organizacao_id" in escopo else {}  # só nas tabelas que têm a coluna
    return {"tabela": tabela, "arquivo": arquivo, "escopo": escopo, "cols": cols, "omitir": {**org, **(omitir or {})},
            "ordem": ordem, "soma_por": soma_por, "arquivo_bin": arquivo_bin}


POR_ESPACO = [
    T("organizacoes", "Espaço", "t.id = ANY(%(orgs)s)", [
        ("id", "Código", "cod"), ("nome", "Nome", "txt"), ("tipo", "Tipo", "txt"), ("status", "Situação", "txt"),
        ("limite_usuarios", "Limite de usuários", "num"), ("criado_em", "Criado em", "dh")],
      omitir={"criado_por": "identifica um usuário", "cliente_id": "agrupador interno"}),
    T("organizacoes_preferencias", "Preferências", "t.organizacao_id = ANY(%(orgs)s)", [
        ("modo_uso", "Modo de uso", "txt"), ("renda_mensal", "Renda mensal", "dinx"), ("tema", "Tema", "txt"),
        ("setup_concluido", "Configuração inicial concluída", "bool"), ("setup_concluido_em", "Configuração concluída em", "dh"), ("setup_transicao", "Marcada como concluída na transição", "bool"), ("nav_atalhos_padrao", "Atalhos padrão", "txt"),
        ("ia_ativa", "Assistente de IA ligado", "bool"), ("ia_analise_automatica", "Análise automática ligada", "bool"),
        ("modulo_empresa", "Módulo Pessoa + Empresa", "bool")], ordem="t.organizacao_id", omitir={"setup_concluido_por": "identifica um usuário"}),
    T("setup_passos", "Configuração inicial (passos)", ORG, [("passo", "Passo", "txt"), ("escolha", "Escolha", "txt"), ("confirmado_em", "Confirmado em", "dh")],
      omitir={"confirmado_por": "identifica um usuário"}, ordem="t.passo"),
    T("ia_uso", "Uso da IA no mês", "t.organizacao_id = ANY(%(orgs)s)", [("mes", "Mês", "txt"), ("usos", "Usos da IA no mês", "num")], ordem="t.mes"),
    T("espaco_modulos", "Módulos", ORG, [("modulo", "Módulo", "txt"), ("ativo", "Ligado", "bool")], ordem="t.modulo"),
    T("acessos", "Pessoas com acesso", ORG, [
        ("id", "Código", "cod"), ("usuario_id", "Pessoa", "ref:usuarios"), ("papel", "Papel", "txt"), ("criado_em", "Acesso desde", "dh"),
        ("perfil", "Perfil de acesso", "txt"), ("telas", "Telas liberadas", "arr"), ("conta_padrao_id", "Conta padrão", "ref:contas")]),
    T("convites", "Convites", ORG, [
        ("id", "Código", "cod"), ("papel_pretendido", "Papel do convite", "txt"), ("criado_em", "Criado em", "dh"),
        ("expira_em", "Expira em", "dh"), ("aceito_em", "Aceito em", "dh")],
      omitir={"email": "e-mail de terceiro", "token": "segredo de acesso", "criado_por": "identifica um usuário"}),
    T("empresas", "Empresas", ORG, [("id", "Código", "cod"), ("nome", "Nome", "txt"), ("ativa", "Ativa", "bool"), ("criado_em", "Criado em", "dh")]),
    T("pessoas", "Pessoas", ORG, [
        ("id", "Código", "cod"), ("nome", "Nome", "txt"), ("criado_em", "Criado em", "dh"), ("disponivel_lancamento", "Disponível nos lançamentos", "bool"),
        ("avatar", "Avatar", "txt"), ("data_nascimento", "Data de nascimento", "data")],
      omitir={"usuario_id": "identifica um usuário"}),
    T("pessoas_fotos", "Fotos das pessoas", _filho("pessoa_id", "pessoas"), [
        ("pessoa_id", "Pessoa", "ref:pessoas"), ("mimetype", "Tipo do arquivo", "txt"), ("atualizado_em", "Atualizada em", "dh")],
      ordem="t.pessoa_id", arquivo_bin=("conteudo", "Fotos", "pessoa_id", "pessoas")),
    T("categorias", "Categorias", ORG, [
        ("id", "Código", "cod"), ("nome", "Nome", "txt"), ("tipo", "Tipo", "txt"), ("palavras_chave", "Palavras-chave", "txt"),
        ("ativa", "Ativa", "bool"), ("ordem", "Ordem", "num"), ("descricao", "Descrição", "txt")]),
    T("subcategorias", "Subcategorias", _filho("categoria_id", "categorias"), [
        ("id", "Código", "cod"), ("categoria_id", "Categoria", "ref:categorias"), ("nome", "Nome", "txt"), ("ativa", "Ativa", "bool")]),
    T("formas_pagamento", "Formas de pagamento", ORG, [
        ("id", "Código", "cod"), ("nome", "Nome", "txt"), ("ativa", "Ativa", "bool"), ("padrao", "Padrão", "bool"),
        ("aplica_a", "Aplica-se a", "txt"), ("permite_parcelamento", "Permite parcelamento", "bool")]),
    T("contas_bancarias", "Contas bancárias", ORG, [
        ("id", "Código", "cod"), ("nome", "Nome", "txt"), ("tipo", "Tipo", "txt"), ("saldo_inicial", "Saldo inicial", "din"),
        ("ativa", "Ativa", "bool"), ("criado_em", "Criada em", "dh"), ("dono_empresa_id", "Empresa dona", "ref:empresas"),
        ("agencia", "Agência", "txt"), ("numero_conta", "Número da conta", "txt"), ("guardado", "Dinheiro guardado", "bool")]),
    T("cartoes", "Cartões", ORG, [
        ("id", "Código", "cod"), ("nome", "Nome", "txt"), ("limite_total", "Limite total", "dinx"), ("dia_fechamento", "Dia de fechamento", "num"),
        ("dia_vencimento", "Dia de vencimento", "num"), ("ativo", "Ativo", "bool"), ("pessoa_id", "Titular", "ref:pessoas"),
        ("banco", "Banco", "txt"), ("final_cartao", "Final do cartão", "txt"), ("dono_empresa_id", "Empresa dona", "ref:empresas")]),
    T("faturas", "Faturas de cartão", _FATURAS, [
        ("id", "Código", "cod"), ("cartao_id", "Cartão", "ref:cartoes"), ("mes_referencia", "Mês de referência", "txt"), ("vencimento", "Vencimento", "data"),
        ("valor_total", "Valor total", "din"), ("valor_minimo", "Valor mínimo", "dinx"), ("limite_total", "Limite total", "dinx"),
        ("limite_utilizado", "Limite utilizado", "dinx"), ("limite_disponivel", "Limite disponível", "dinx"),
        ("arquivo_origem", "Arquivo de origem", "txt"), ("importado_em", "Importada em", "dh"),
        ("numero_cartao_origem", "Cartão na fatura", "txt"), ("previa", "Prévia (fatura aberta)", "bool")],
      omitir={"importado_por": "identifica um usuário"}),
    T("lancamentos_cartao", "Compras no cartão", _LCARTAO, [
        ("id", "Código", "cod"), ("fatura_id", "Fatura", "ref:faturas"), ("data_iso", "Data", "data"), ("descricao", "Descrição", "txt"),
        ("cidade", "Cidade", "txt"), ("valor", "Valor", "din"), ("sinal", "Débito (D) ou crédito (C)", "txt"),
        ("parcela_atual", "Parcela atual", "num"), ("parcela_total", "Total de parcelas", "num"), ("parcelada", "Parcelada", "bool"),
        ("tipo", "Tipo", "txt"), ("categoria_id", "Categoria", "ref:categorias"), ("pessoa_id", "Pessoa", "ref:pessoas"),
        ("fornecedor", "Fornecedor", "txt"), ("nao_projetar", "Não projetar nos meses seguintes", "bool"),
        ("destino_empresa_id", "Para quem", "ref:para_quem")], ordem="t.data_iso, t.id", soma_por="sinal"),
    T("lancamentos", "Lançamentos", ORG, [
        ("id", "Código", "cod"), ("data", "Data", "data"), ("tipo", "Tipo", "txt"), ("valor", "Valor", "din"), ("descricao", "Descrição", "txt"),
        ("categoria_id", "Categoria", "ref:categorias"), ("subcategoria_id", "Subcategoria", "ref:subcategorias"),
        ("forma_pagamento_id", "Forma de pagamento", "ref:formas"), ("cartao_id", "Cartão", "ref:cartoes"), ("pessoa_id", "Pessoa", "ref:pessoas"),
        ("grupo_parcelamento_id", "Grupo de parcelamento", "txt"), ("parcela_atual", "Parcela atual", "num"), ("parcela_total", "Total de parcelas", "num"),
        ("recorrente_template_id", "Modelo recorrente", "ref:templates"), ("observacao", "Observação", "txt"), ("criado_em", "Criado em", "dh"),
        ("taxa_juros_mensal", "Taxa de juros mensal (%)", "pct"), ("conta_bancaria_id", "Conta", "ref:contas"),
        ("destino_empresa_id", "Para quem", "ref:para_quem"), ("transferencia_id", "Código da transferência", "cod"),
        ("fora_do_resultado", "Fora do resultado", "bool"), ("fatura_mes", "Mês da fatura", "txt"),
        ("conciliado_fatura_id", "Fatura conciliada", "ref:faturas")],
      omitir={"criado_por": "identifica um usuário"}, ordem="t.data, t.id", soma_por="tipo"),
    T("lancamentos_anexos", "Anexos dos lançamentos", _filho("lancamento_id", "lancamentos"), [
        ("id", "Código", "cod"), ("lancamento_id", "Código do lançamento", "cod"), ("nome_arquivo", "Nome do arquivo", "txt"),
        ("mimetype", "Tipo do arquivo", "txt"), ("tamanho_bytes", "Tamanho (bytes)", "num"), ("criado_em", "Anexado em", "dh")],
      arquivo_bin=("conteudo", "Anexos", "id", None)),
    T("lancamentos_lixeira", "Lixeira de lançamentos", ORG, [
        ("id", "Código", "cod"), ("dados", "Data do lançamento excluído", "json:data"), ("dados", "Tipo", "json:tipo"),
        ("dados", "Valor", "json:valor"), ("dados", "Descrição", "json:descricao"),
        ("excluido_em", "Excluído em", "dh"), ("restaurado_em", "Restaurado em", "dh")],
      omitir={"excluido_por": "identifica um usuário"}),
    T("lancamentos_recorrentes_templates", "Lançamentos recorrentes", ORG, [
        ("id", "Código", "cod"), ("nome", "Nome", "txt"), ("valor", "Valor", "din"), ("categoria_id", "Categoria", "ref:categorias"),
        ("forma_pagamento_id", "Forma de pagamento", "ref:formas"), ("frequencia", "Frequência", "txt"), ("ativo", "Ativo", "bool"),
        ("conta_bancaria_id", "Conta", "ref:contas")]),
    T("transferencias_contas", "Transferências entre contas", ORG, [
        ("id", "Código", "cod"), ("conta_origem_id", "Conta de origem", "ref:contas"), ("conta_destino_id", "Conta de destino", "ref:contas"),
        ("valor", "Valor", "din"), ("data", "Data", "data"), ("descricao", "Descrição", "txt"), ("criado_em", "Criada em", "dh")],
      omitir={"criado_por": "identifica um usuário"}, ordem="t.data, t.id"),
    T("pagamentos_fatura", "Pagamentos de fatura", ORG, [
        ("id", "Código", "cod"), ("cartao_id", "Cartão", "ref:cartoes"), ("mes_referencia", "Mês da fatura", "txt"),
        ("conta_bancaria_id", "Conta", "ref:contas"), ("valor", "Valor", "din"), ("data", "Data", "data"), ("descricao", "Descrição", "txt"),
        ("criado_em", "Criado em", "dh")], omitir={"criado_por": "identifica um usuário"}, ordem="t.data, t.id"),
    T("compromissos_cartao", "Compromissos de cartão", ORG, [
        ("id", "Código", "cod"), ("descricao", "Descrição", "txt"), ("valor_parcela", "Valor da parcela", "din"),
        ("num_parcelas", "Parcelas", "num"), ("mes_inicial", "Mês inicial", "txt"), ("pessoa_id", "Pessoa", "ref:pessoas"), ("criado_em", "Criado em", "dh")]),
    T("dividas", "Dívidas", ORG, [
        ("id", "Código", "cod"), ("nome", "Nome", "txt"), ("tipo", "Tipo", "txt"), ("valor_inicial", "Valor inicial", "din"),
        ("taxa_juros", "Taxa de juros (%)", "pct"), ("num_parcelas", "Parcelas", "num"), ("valor_parcela", "Valor da parcela", "dinx"),
        ("data_inicio", "Início", "data"), ("dia_vencimento", "Dia de vencimento", "num"), ("status", "Situação", "txt"), ("criado_em", "Criada em", "dh")]),
    T("dividas_parcelas", "Parcelas das dívidas", _filho("divida_id", "dividas"), [
        ("id", "Código", "cod"), ("divida_id", "Dívida", "ref:dividas"), ("numero", "Número da parcela", "num"), ("vencimento", "Vencimento", "data"),
        ("valor", "Valor", "din"), ("paga", "Paga", "bool"), ("pago_em", "Paga em", "data"), ("lancamento_id", "Código do lançamento", "cod")]),
    T("gastos_fixos", "Gastos fixos", ORG, [
        ("id", "Código", "cod"), ("nome", "Nome", "txt"), ("valor", "Valor", "din"), ("estimado", "Valor estimado", "bool"), ("dia_mes", "Dia do mês", "num"),
        ("frequencia", "Frequência", "txt"), ("mes_inicio", "Mês de início", "txt"), ("mes_fim", "Mês de fim", "txt"), ("no_cartao", "No cartão", "bool"),
        ("categoria_id", "Categoria", "ref:categorias"), ("ativo", "Ativo", "bool"), ("criado_em", "Criado em", "dh"),
        ("destino_empresa_id", "Para quem", "ref:para_quem"), ("fornecedor", "Fornecedor", "txt"), ("observacao", "Observação", "txt"),
        ("em_folha", "Descontado em folha", "bool"), ("conta_bancaria_id", "Conta", "ref:contas")]),
    T("holerites", "Holerites", ORG, [
        ("id", "Código", "cod"), ("pessoa_id", "Pessoa", "ref:pessoas"), ("competencia", "Competência", "txt"), ("fonte", "Fonte", "txt"),
        ("tipo_folha", "Tipo de folha", "txt"), ("bruto", "Bruto", "din"), ("descontos", "Descontos", "din"), ("liquido", "Líquido", "din"),
        ("base_ir", "Base do IR", "din"), ("autenticacao", "Autenticação", "txt"), ("emitido_em", "Emitido em", "data"),
        ("lancamento_id", "Código do lançamento", "cod"), ("criado_em", "Criado em", "dh")], omitir={"criado_por": "identifica um usuário"}),
    T("holerite_itens", "Itens dos holerites", _filho("holerite_id", "holerites"), [
        ("id", "Código", "cod"), ("holerite_id", "Holerite", "ref:holerites"), ("natureza", "Natureza", "txt"), ("descricao", "Descrição", "txt"),
        ("prazo", "Prazo", "num"), ("valor", "Valor", "din"), ("classe", "Classe", "txt"), ("ordem", "Ordem", "num")]),
    T("investimentos", "Investimentos", ORG, [
        ("id", "Código", "cod"), ("nome", "Nome", "txt"), ("tipo", "Tipo", "txt"), ("valor_inicial", "Valor inicial", "din"), ("data_inicio", "Início", "data"),
        ("parcela_mensal", "Parcela mensal", "dinx"), ("prazo_meses", "Prazo (meses)", "num"), ("contemplado", "Contemplado", "bool"),
        ("data_contemplacao", "Data da contemplação", "data"), ("criado_em", "Criado em", "dh")]),
    T("investimentos_movimentos", "Movimentos dos investimentos", _filho("investimento_id", "investimentos"), [
        ("id", "Código", "cod"), ("investimento_id", "Investimento", "ref:investimentos"), ("data", "Data", "data"),
        ("valor_atual", "Valor atual", "dinx"), ("aporte", "Aporte", "din"), ("observacao", "Observação", "txt")]),
    T("lembretes", "Lembretes de contas", ORG, [
        ("id", "Código", "cod"), ("nome", "Nome", "txt"), ("valor_estimado", "Valor estimado", "din"), ("vencimento", "Vencimento", "data"),
        ("recorrencia", "Recorrência", "txt"), ("status", "Situação", "txt"), ("lancamento_id", "Código do lançamento", "cod")]),
    T("lembretes_vencimento", "Meus lembretes de vencimento", ORG_USUARIO, [
        ("id", "Código", "cod"), ("nome", "Nome", "txt"), ("dia_mes", "Dia do mês", "num"), ("dias_antes", "Avisar dias antes", "num"),
        ("valor_estimado", "Valor estimado", "din"), ("por_email", "Por e-mail", "bool"), ("ativo", "Ativo", "bool"),
        ("ultimo_disparo", "Último aviso", "data"), ("criado_em", "Criado em", "dh")], omitir={"usuario_id": "é sempre o seu"}),
    T("metas", "Metas", ORG, [
        ("id", "Código", "cod"), ("nome", "Nome", "txt"), ("valor_alvo", "Valor alvo", "dinx"), ("prazo", "Prazo", "data"),
        ("valor_acumulado", "Valor acumulado", "din"), ("criado_em", "Criada em", "dh"), ("descricao", "Descrição", "txt"),
        ("valor_atual", "Valor atual", "dinx"), ("data_alvo", "Data alvo", "data"), ("status", "Situação", "txt")]),
    T("metas_movimentos", "Movimentos das metas", _filho("meta_id", "metas"), [
        ("id", "Código", "cod"), ("meta_id", "Meta", "ref:metas"), ("data", "Data", "data"), ("valor", "Valor", "din"), ("observacao", "Observação", "txt")]),
    T("cupons", "Compras detalhadas (cupons)", ORG, [
        ("id", "Código", "cod"), ("estabelecimento", "Mercado", "txt"), ("data", "Data", "data"), ("total", "Total do cupom", "dinx"), ("origem", "Origem", "txt"),
        ("lancamento_id", "Gasto ligado", "cod"), ("lancamento_cartao_id", "Compra do cartão ligada", "cod"), ("criado_em", "Criado em", "dh"),
        ("lista_id", "Lista de compras", "ref:listas"), ("chave_acesso", "Chave de acesso da nota", "txt"), ("status", "Situação", "txt"), ("ida_id", "Ida (código)", "cod")],
      omitir={"criado_por": "identifica um usuário"}),
    T("listas_compras", "Listas de compras", ORG, [
        ("id", "Código", "cod"), ("nome", "Nome", "txt"), ("mercado", "Mercado", "txt"), ("status", "Situação", "txt"), ("comprador_id", "Comprador", "ref:usuarios"),
        ("assumida_em", "Compra assumida em", "dh"), ("finalizada_em", "Finalizada em", "dh"), ("observacao", "Observação", "txt"), ("criado_em", "Criada em", "dh"),
        ("lista_origem_id", "Continuação da lista", "ref:listas")],
      omitir={"criado_por": "identifica um usuário"}),
    T("lista_itens", "Itens das listas de compras", _filho("lista_id", "listas_compras"), [
        ("id", "Código", "cod"), ("lista_id", "Lista", "ref:listas"), ("posicao", "Posição", "num"), ("descricao", "Item", "txt"), ("quantidade", "Quantidade", "dinx"),
        ("unidade", "Unidade", "txt"), ("observacao", "Observação", "txt"), ("chave_item", "Item (nome normalizado)", "txt"), ("estado", "Situação", "txt"), ("fora_da_lista", "Fora da lista", "bool"),
        ("marcado_em", "Marcado em", "dh"), ("cupom_item_id", "Item do cupom", "cod"), ("ida_id", "Ida (código)", "cod"), ("levado_para_lista_id", "Levado para a lista", "ref:listas")],
      omitir={"marcado_por": "identifica um usuário"}),
    T("lista_idas", "Idas às compras de cada lista", _filho("lista_id", "listas_compras"), [
        ("id", "Código", "cod"), ("lista_id", "Lista", "ref:listas"), ("numero", "Ida nº", "num"), ("mercado", "Mercado", "txt"), ("comprador_id", "Comprador", "ref:usuarios"),
        ("status", "Situação", "txt"), ("iniciada_em", "Iniciada em", "dh"), ("finalizada_em", "Finalizada em", "dh")]),
    T("lista_marcas", "Marcações de cada ida", "t.ida_id IN (SELECT i.id FROM lista_idas i JOIN listas_compras l ON l.id = i.lista_id WHERE l.organizacao_id = ANY(%(orgs)s))", [
        ("id", "Código", "cod"), ("ida_id", "Ida (código)", "cod"), ("item_id", "Item da lista (código)", "cod"), ("estado", "Situação", "txt"), ("marcado_em", "Marcado em", "dh")],
      omitir={"marcado_por": "identifica um usuário"}),
    T("cupom_itens", "Itens dos cupons", _filho("cupom_id", "cupons"), [
        ("id", "Código", "cod"), ("cupom_id", "Cupom", "ref:cupons"), ("posicao", "Posição", "num"), ("descricao", "Item", "txt"), ("quantidade", "Quantidade", "dinx"),
        ("unidade", "Unidade", "txt"), ("preco_unitario", "Preço unitário", "dinx"), ("total", "Total do item", "dinx"), ("codigo_barras", "Código de barras", "txt")]),
    T("cupom_grupos", "Pareamento de itens das compras", ORG, [("chave_item", "Item (nome normalizado)", "txt"), ("grupo", "Tipo de produto", "txt")], ordem="t.chave_item"),
    T("parceiros", "Parceiros (clientes e fornecedores)", ORG, [
        ("id", "Código", "cod"), ("nome", "Nome", "txt"), ("tipo", "Tipo", "txt"), ("documento", "Documento", "txt"), ("email", "E-mail", "txt"),
        ("telefone", "Telefone", "txt"), ("observacao", "Observação", "txt"), ("ativo", "Ativo", "bool"), ("criado_em", "Criado em", "dh")]),
    T("planejamentos", "Planejamento (limites por categoria)", ORG, [
        ("id", "Código", "cod"), ("mes_referencia", "Mês", "txt"), ("categoria_id", "Categoria", "ref:categorias"), ("valor_limite", "Limite", "din")],
      ordem="t.mes_referencia, t.id"),
    T("regras_categoria", "Regras de categoria", ORG, [("id", "Código", "cod"), ("chave", "Texto reconhecido", "txt"), ("categoria_id", "Categoria", "ref:categorias")]),
    T("regras_fornecedor", "Memória por estabelecimento", ORG, [
        ("id", "Código", "cod"), ("padrao", "Texto reconhecido", "txt"), ("nome", "Nome", "txt"), ("categoria_id", "Categoria", "ref:categorias"),
        ("criado_em", "Criada em", "dh"), ("define_destino", "Define 'para quem'", "bool"), ("destino_empresa_id", "Para quem", "ref:para_quem")]),
    T("titulos", "Contas a pagar e a receber", ORG, [
        ("id", "Código", "cod"), ("tipo", "Tipo", "txt"), ("descricao", "Descrição", "txt"), ("parceiro_id", "Parceiro", "ref:parceiros"),
        ("categoria_id", "Categoria", "ref:categorias"), ("valor", "Valor", "din"), ("vencimento", "Vencimento", "data"),
        ("numero_documento", "Número do documento", "txt"), ("observacao", "Observação", "txt"), ("parcela_atual", "Parcela atual", "num"),
        ("parcela_total", "Total de parcelas", "num"), ("status", "Situação", "txt"), ("data_pagamento", "Pago em", "data"),
        ("valor_pago", "Valor pago", "din"), ("forma_pagamento_id", "Forma de pagamento", "ref:formas"),
        ("lancamento_id", "Código do lançamento", "cod"), ("criado_em", "Criado em", "dh")],
      omitir={"criado_por": "identifica um usuário"}, soma_por="tipo"),
    T("titulos_avisos", "Avisos de contas a pagar e a receber", _filho("titulo_id", "titulos"), [
        ("titulo_id", "Conta", "ref:titulos"), ("fase", "Fase do aviso", "txt"), ("criado_em", "Criado em", "dh")], ordem="t.titulo_id, t.fase"),
    T("acertos", "Acertos com empresas", ORG, [
        ("id", "Código", "cod"), ("empresa_id", "Empresa", "ref:empresas"), ("data", "Data", "data"), ("valor", "Valor", "din"),
        ("sentido", "Sentido", "txt"), ("descricao", "Descrição", "txt"), ("criado_em", "Criado em", "dh")], soma_por="sentido"),
    T("assinatura_status", "Situação das assinaturas", ORG, [
        ("id", "Código", "cod"), ("chave", "Assinatura", "txt"), ("status", "Situação", "txt"), ("atualizado_em", "Atualizada em", "dh")]),
    T("trilha_marcas", "Passo a passo (passos concluídos)", ORG, [("passo", "Passo", "txt"), ("marcado_em", "Concluído em", "dh")],
      omitir={"marcado_por": "identifica um usuário"}, ordem="t.marcado_em"),
    T("ia_mensagens", "Minhas conversas com o assistente de IA", ORG_USUARIO, [
        ("id", "Código", "cod"), ("tipo", "Tipo", "txt"), ("mes_referencia", "Mês", "txt"), ("texto", "Texto", "txt"), ("criado_em", "Criada em", "dh")],
      omitir={"usuario_id": "é sempre o seu"}),
    T("mentor_mensagens", "Minhas conversas com o mentor", ORG_USUARIO, [
        ("id", "Código", "cod"), ("tipo", "Tipo", "txt"), ("texto", "Texto", "txt"), ("criado_em", "Criada em", "dh")],
      omitir={"usuario_id": "é sempre o seu"}),
    T("notificacoes", "Minhas notificações", ORG_USUARIO, [
        ("id", "Código", "cod"), ("tipo", "Tipo", "txt"), ("titulo", "Título", "txt"), ("mensagem", "Mensagem", "txt"), ("link", "Link", "txt"),
        ("lida", "Lida", "bool"), ("criado_em", "Criada em", "dh")], omitir={"usuario_id": "é sempre o seu"}),
    T("auditoria", "Histórico de acessos e alterações", ORG, [
        ("id", "Código", "cod"), ("ocorrido_em", "Quando", "dh"), ("tipo", "O que aconteceu", "txt"), ("alvo", "Sobre qual registro", "txt"),
        ("ip_truncado", "Rede (IP truncado)", "txt")], omitir={"usuario_id": "identifica um usuário"}),
    T("exclusoes", "Pedidos de exclusão do espaço", ORG, [
        ("id", "Código", "cod"), ("organizacao_nome", "Nome do espaço", "txt"), ("solicitado_em", "Pedido em", "dh"),
        ("exportou_antes", "Exportou antes", "bool"), ("prazo_ate", "Prazo para desistir", "dh"), ("status", "Situação", "txt"),
        ("cancelada_em", "Cancelado em", "dh"), ("executada_em", "Executado em", "dh")],
      omitir={"solicitado_por": "identifica um usuário", "contagens": "contagens técnicas internas"}),
]

# arquivos que não pertencem a um espaço só (ficam na raiz do zip)
NA_RAIZ = [
    T("transferencias", "Transferências entre espaços", "t.org_origem_id = ANY(%(orgs)s) AND t.org_destino_id = ANY(%(orgs)s)", [
        ("id", "Código", "cod"), ("operacao", "Operação", "txt"), ("data", "Data", "data"), ("valor", "Valor", "din"), ("descricao", "Descrição", "txt"),
        ("org_origem_id", "Espaço de origem", "ref:orgs"), ("org_destino_id", "Espaço de destino", "ref:orgs"),
        ("lancamento_origem_id", "Código do lançamento de origem", "cod"), ("lancamento_destino_id", "Código do lançamento de destino", "cod"),
        ("criado_em", "Criada em", "dh")],
      omitir={"cliente_id": "agrupador interno", "criado_por": "identifica um usuário"}, ordem="t.data, t.id"),
    T("notificacoes_config", "Meus avisos (configuração)", "t.usuario_id = %(me)s", [
        ("alerta_vencimento_fatura", "Avisar vencimento de fatura", "bool"), ("antecedencia_vencimento_dias", "Dias de antecedência (fatura)", "num"),
        ("alerta_limite_cartao", "Avisar limite do cartão", "bool"), ("alerta_lembrete", "Avisar lembretes", "bool"),
        ("antecedencia_lembrete_dias", "Dias de antecedência (lembrete)", "num"), ("lembrete_diario", "Lembrete diário", "bool"),
        ("horario_lembrete_diario", "Horário do lembrete diário", "txt")], omitir={"usuario_id": "é sempre o seu"}, ordem="t.usuario_id"),
    T("aceites", "Meus aceites da política e dos termos", "t.usuario_id = %(me)s", [
        ("id", "Código", "cod"), ("documento", "Documento", "txt"), ("versao", "Versão", "txt"), ("aceito_em", "Aceito em", "dh"),
        ("ip_truncado", "Rede (IP truncado)", "txt")], omitir={"usuario_id": "é sempre o seu"}, ordem="t.aceito_em, t.id"),
]

EXCLUIDAS = {
    "clientes": "agrupador interno; o nome do espaço está no arquivo 'Espaço'",
    "usuarios": "as pessoas com acesso estão em 'Pessoas com acesso', sem e-mail, identificador do Google nem outros dados de login",
    "alertas_observacao": "liga usuários a usuários (configuração de quem acompanha quem)",
    "mentor_preferencias": "estado técnico do mentor (ligado/desligado)",
    "mentor_uso": "contador técnico de uso do mentor",
    "mentor_vistos": "controle técnico de dicas já mostradas",
    "migracoes_aplicadas": "controle técnico de quais atualizações do banco já rodaram (não é dado do espaço)",
}

# tabelas de nomes: id -> rótulo (carregadas uma vez, só dos espaços do escopo)
_LOOKUPS = {
    "categorias": "SELECT id, nome AS r FROM categorias WHERE organizacao_id = ANY(%(orgs)s)",
    "subcategorias": "SELECT s.id, s.nome AS r FROM subcategorias s JOIN categorias c ON c.id = s.categoria_id WHERE c.organizacao_id = ANY(%(orgs)s)",
    "contas": "SELECT id, nome AS r FROM contas_bancarias WHERE organizacao_id = ANY(%(orgs)s)",
    "cartoes": "SELECT id, nome AS r FROM cartoes WHERE organizacao_id = ANY(%(orgs)s)",
    "pessoas": "SELECT id, nome AS r FROM pessoas WHERE organizacao_id = ANY(%(orgs)s)",
    "formas": "SELECT id, nome AS r FROM formas_pagamento WHERE organizacao_id = ANY(%(orgs)s)",
    "empresas": "SELECT id, nome AS r FROM empresas WHERE organizacao_id = ANY(%(orgs)s)",
    "faturas": ("SELECT f.id, c.nome || ' - ' || f.mes_referencia AS r FROM faturas f JOIN cartoes c ON c.id = f.cartao_id "
                "WHERE c.organizacao_id = ANY(%(orgs)s)"),
    "templates": "SELECT id, nome AS r FROM lancamentos_recorrentes_templates WHERE organizacao_id = ANY(%(orgs)s)",
    "dividas": "SELECT id, nome AS r FROM dividas WHERE organizacao_id = ANY(%(orgs)s)",
    "holerites": ("SELECT h.id, coalesce(p.nome, 'sem pessoa') || ' - ' || h.competencia AS r FROM holerites h "
                  "LEFT JOIN pessoas p ON p.id = h.pessoa_id WHERE h.organizacao_id = ANY(%(orgs)s)"),
    "investimentos": "SELECT id, nome AS r FROM investimentos WHERE organizacao_id = ANY(%(orgs)s)",
    "metas": "SELECT id, nome AS r FROM metas WHERE organizacao_id = ANY(%(orgs)s)",
    "listas": "SELECT id, nome AS r FROM listas_compras WHERE organizacao_id = ANY(%(orgs)s)",
    "cupons": "SELECT id, estabelecimento || ' - ' || data::text AS r FROM cupons WHERE organizacao_id = ANY(%(orgs)s)",
    "parceiros": "SELECT id, nome AS r FROM parceiros WHERE organizacao_id = ANY(%(orgs)s)",
    "titulos": "SELECT id, descricao AS r FROM titulos WHERE organizacao_id = ANY(%(orgs)s)",
    "orgs": "SELECT id, nome AS r FROM organizacoes WHERE id = ANY(%(orgs)s)",
    # só o NOME de quem tem acesso aos espaços exportados (nunca e-mail)
    "usuarios": ("SELECT u.id, coalesce(u.nome, 'Pessoa convidada') AS r FROM usuarios u "
                 "WHERE u.id IN (SELECT usuario_id FROM acessos WHERE organizacao_id = ANY(%(orgs)s))"),
}


# --------------------------------------------------------------------------- formatação
def _fmt_din(v, casas=2):
    return f"{Decimal(v):.{casas}f}".replace(".", ",")


def _fmt_dh(v):
    return v.astimezone(FUSO).strftime("%d/%m/%Y %H:%M")


def _seguro(texto):
    """Planilha não pode executar texto vindo de extrato: o que começa com = + - @ ganha um apóstrofo na frente."""
    return "'" + texto if texto and texto[0] in "=+-@\t\r" else texto


def _valor_json(dados, chave):
    if isinstance(dados, str):
        try:
            dados = json.loads(dados)
        except ValueError:
            return ""
    v = (dados or {}).get(chave)
    return "" if v is None else str(v).replace(".", ",") if chave == "valor" else _seguro(str(v))


def formatar(valor, tipo, lookups):
    if tipo.startswith("json:"):
        raise AssertionError("tratado fora")
    if tipo == "ref:para_quem":  # sem empresa escolhida = a própria família (regra do app)
        return "Família" if valor is None else lookups["empresas"].get(valor, f"(código {valor})")
    if valor is None:
        return ""
    if tipo == "bool":
        return "Sim" if valor else "Não"
    if tipo in ("din", "dinx"):
        return _fmt_din(valor)
    if tipo == "pct":
        return _fmt_din(valor, 3)
    if tipo == "data":
        return valor.strftime("%d/%m/%Y")
    if tipo == "dh":
        return _fmt_dh(valor)
    if tipo == "arr":
        return ", ".join(str(x) for x in valor)
    if tipo == "num" or tipo == "cod":
        return str(valor)
    if tipo.startswith("ref:"):
        nome = tipo[4:]
        return lookups[nome].get(valor, f"(código {valor})")
    return _seguro(str(valor))


def _nome_seguro(texto, padrao="arquivo"):
    t = unicodedata.normalize("NFC", str(texto or "")).replace("/", "-").replace("\\", "-")
    t = re.sub(r"[^\w .\-()]", "", t, flags=re.UNICODE).strip(" .")
    return t[:80] or padrao


# --------------------------------------------------------------------------- exportação
def _carregar_lookups(cur, orgs):
    out = {}
    for nome, sql in _LOOKUPS.items():
        cur.execute(sql, {"orgs": orgs})
        out[nome] = {r["id"]: r["r"] for r in cur.fetchall()}
    return out


def _tabela(cur, spec, params, lookups):
    """(cabeçalho, linhas formatadas, linhas cruas)"""
    cur.execute(f"SELECT t.* FROM {spec['tabela']} t WHERE {spec['escopo']} ORDER BY {spec['ordem']}", params)
    cru = cur.fetchall()
    cab = [r for _, r, _ in spec["cols"]]
    linhas = []
    for row in cru:
        linhas.append([_valor_json(row[c], t[5:]) if t.startswith("json:") else formatar(row[c], t, lookups) for c, _, t in spec["cols"]])
    return cab, linhas, cru


def _conferir(cur, spec, params, cru):
    """Contagem e somas pelo SQL, na mesma fotografia, contra o que foi escrito. Devolve [(coluna, soma)]."""
    n = len(cru)
    cols_din = [c for c, _, t in spec["cols"] if t == "din"]
    sel = ", ".join(["count(*) AS n"] + [f"coalesce(sum(t.{c}), 0) AS s_{c}" for c in cols_din])
    cur.execute(f"SELECT {sel} FROM {spec['tabela']} t WHERE {spec['escopo']}", params)
    banco = cur.fetchone()
    if banco["n"] != n:
        raise ExportacaoDivergente(f"{spec['arquivo']}: {n} linhas no arquivo, {banco['n']} no banco")
    saida = []
    for c in cols_din:
        soma = sum((Decimal(r[c]) for r in cru if r[c] is not None), Decimal("0"))
        if soma != Decimal(banco[f"s_{c}"]):
            raise ExportacaoDivergente(f"{spec['arquivo']}: soma de {c} diferente do banco")
        saida.append((c, soma))
    return saida


def _linhas_conferencia(spec, pasta, cru, somas):
    rotulo = {c: r for c, r, _ in spec["cols"]}
    base = [pasta, spec["arquivo"] + ".csv", spec["tabela"], len(cru)]
    out = []
    if not somas:
        return [base + ["", ""]]
    for c, soma in somas:
        if spec["soma_por"]:
            grupos = defaultdict(Decimal)
            for r in cru:
                if r[c] is not None:
                    grupos[r[spec["soma_por"]]] += Decimal(r[c])
            for g_ in sorted(grupos, key=str):
                out.append(base + [f"{rotulo[c]} ({spec['soma_por']} = {g_})", _fmt_din(grupos[g_])])
        out.append(base + [f"{rotulo[c]} (total)" if spec["soma_por"] else rotulo[c], _fmt_din(soma)])
    return out


def _csv_bytes(cab, linhas):
    buf = io.StringIO(newline="")
    w = csv.writer(buf, delimiter=";", lineterminator="\r\n")
    w.writerow(cab)
    w.writerows(linhas)
    return buf.getvalue().encode("utf-8-sig")  # BOM: o Excel abre com acentos certos


def gerar_zip(usuario_id, org_ids):
    """Devolve (bytes_do_zip, resumo). Levanta ExportacaoDivergente se algo não bater com o banco."""
    org_ids = sorted({int(o) for o in org_ids})
    conn = db.get_conn()
    conn.rollback()
    with conn.cursor() as cur:
        cur.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY")  # uma fotografia só: tudo bate entre si
        cur.execute("SELECT id, nome, tipo FROM organizacoes WHERE id = ANY(%s) ORDER BY (tipo <> 'familia'), nome", (org_ids,))
        espacos = cur.fetchall()
        if len(espacos) != len(org_ids):
            raise ValueError("espaço inexistente")
        lookups_todos = _carregar_lookups(cur, org_ids)
        mem = io.BytesIO()
        conf = [["Pasta", "Arquivo", "Tabela no banco", "Linhas", "Coluna somada", "Soma"]]
        resumo = OrderedDict()
        anexos_pulados = False
        with zipfile.ZipFile(mem, "w", zipfile.ZIP_DEFLATED) as z:
            def escrever(nome, dados):
                z.writestr(zipfile.ZipInfo(nome, date_time=datetime.now(FUSO).timetuple()[:6]), dados, zipfile.ZIP_DEFLATED)

            for i, esp in enumerate(espacos, 1):
                pasta = f"{i:02d} - {_nome_seguro(esp['nome'], 'Espaco')}"
                params = {"orgs": [esp["id"]], "me": usuario_id}
                lookups = _carregar_lookups(cur, [esp["id"]])
                for spec in POR_ESPACO:
                    cab, linhas, cru = _tabela(cur, spec, params, lookups)
                    somas = _conferir(cur, spec, params, cru)
                    escrever(f"{pasta}/{spec['arquivo']}.csv", _csv_bytes(cab, linhas))
                    conf.extend(_linhas_conferencia(spec, pasta, cru, somas))
                    resumo[(pasta, spec["arquivo"])] = len(cru)
                    if spec["arquivo_bin"]:
                        col, subpasta, idcol, reftab = spec["arquivo_bin"]
                        total = sum((r.get("tamanho_bytes") or 0) for r in cru) if spec["tabela"] == "lancamentos_anexos" else 0
                        if total > LIMITE_ANEXOS_BYTES:
                            anexos_pulados = True
                            continue
                        cur.execute(f"SELECT t.{idcol} AS k, t.mimetype, t.{col} AS c FROM {spec['tabela']} t WHERE {spec['escopo']} ORDER BY t.{idcol}", params)
                        for r in cur.fetchall():
                            if r["c"] is None:
                                continue
                            if reftab:
                                nome = _nome_seguro(lookups[reftab].get(r["k"], r["k"]))
                                ext = {"image/jpeg": ".jpg", "image/png": ".png", "image/webp": ".webp"}.get(r["mimetype"], ".bin")
                                destino = f"{pasta}/{subpasta}/{nome}{ext}"
                            else:
                                nome_arq = next((x["nome_arquivo"] for x in cru if x["id"] == r["k"]), "arquivo")
                                destino = f"{pasta}/{subpasta}/{r['k']} - {_nome_seguro(nome_arq)}"
                            escrever(destino, bytes(r["c"]))
            if len(espacos) > 1:  # transferências entre espaços só existem quando há mais de um
                for spec in NA_RAIZ[:1]:
                    params = {"orgs": org_ids, "me": usuario_id}
                    cab, linhas, cru = _tabela(cur, spec, params, lookups_todos)
                    somas = _conferir(cur, spec, params, cru)
                    escrever(f"{spec['arquivo']}.csv", _csv_bytes(cab, linhas))
                    conf.extend(_linhas_conferencia(spec, "(raiz)", cru, somas))
                    resumo[("(raiz)", spec["arquivo"])] = len(cru)
            for spec in NA_RAIZ[1:]:
                params = {"orgs": org_ids, "me": usuario_id}
                cab, linhas, cru = _tabela(cur, spec, params, lookups_todos)
                somas = _conferir(cur, spec, params, cru)
                escrever(f"{spec['arquivo']}.csv", _csv_bytes(cab, linhas))
                conf.extend(_linhas_conferencia(spec, "(raiz)", cru, somas))
                resumo[("(raiz)", spec["arquivo"])] = len(cru)
            escrever("conferencia.csv", _csv_bytes(conf[0], conf[1:]))
            escrever("LEIA-ME.txt", leia_me([e["nome"] for e in espacos], anexos_pulados).encode("utf-8-sig"))
    conn.rollback()  # fim da fotografia de leitura
    return mem.getvalue(), resumo


def leia_me(nomes_espacos, anexos_pulados=False):
    agora = datetime.now(FUSO).strftime("%d/%m/%Y às %H:%M")
    t = f"""HUB-J FLUX — SEUS DADOS
Gerado em {agora} (horário de Brasília). Formato {VERSAO_FORMATO}.

Espaços incluídos: {', '.join(nomes_espacos)}.

COMO ABRIR
- Cada arquivo .csv abre no Excel ou no Google Planilhas (separador ponto e vírgula, texto em UTF-8).
- Há uma pasta por espaço (Família, Empresa...). Em cada pasta, um arquivo por assunto: Lançamentos, Compras no cartão, Contas bancárias etc.
- Dinheiro aparece em reais com vírgula (1234,56). Datas no formato dia/mês/ano, no horário de Brasília.
- Em vez de números de código, os arquivos mostram os nomes (conta, categoria, cartão, pessoa e "Para quem": Família ou o nome da empresa).
  A coluna "Código" é só um número de identificação do registro.
- Textos que começam com = + - ou @ ganham um apóstrofo (') na frente, para a planilha nunca tratar o conteúdo como fórmula.
- Anexos e fotos estão nas subpastas "Anexos" e "Fotos" do espaço.{' (Os anexos passaram do limite de tamanho e não foram incluídos; a lista deles está no arquivo CSV.)' if anexos_pulados else ''}

COMO CONFERIR
- O arquivo conferencia.csv lista, para cada arquivo, quantas linhas ele tem e a soma das colunas de dinheiro.
  Esses números foram conferidos contra o banco no momento da exportação; se algum não batesse, este arquivo não seria entregue.
- Para conferir você mesmo: abra um CSV, conte as linhas (sem o cabeçalho) e some a coluna de valor. Em Lançamentos e em Compras no cartão
  a soma vem separada por tipo (receita/despesa) e por débito/crédito, porque somar tudo junto não tem significado.

O QUE NÃO ESTÁ NESTE ARQUIVO (por segurança e privacidade)
"""
    t += """- E-mails, identificadores de login (Google) e outros dados de acesso de qualquer pessoa.
- Links e chaves de convite e qualquer chave secreta do sistema.
- Quem executou cada ação: o histórico mostra o que aconteceu e quando, sem identificar a pessoa por número interno.
- Controles técnicos do app (agrupadores internos, dicas já mostradas, contadores de uso do mentor e a configuração de quem acompanha quem nos alertas).
"""
    t += """
SOBRE OS DADOS DE OUTRAS PESSOAS
Este arquivo traz os dados dos espaços de que você é administrador. Conversas, notificações e lembretes pessoais são só os seus.
Dados de outras pessoas que usam o app (e-mail, login, conversas) não estão aqui.

Dúvidas: fale com quem administra o HUB-J FLUX.
"""
    return t

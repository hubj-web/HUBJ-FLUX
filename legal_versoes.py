# -*- coding: utf-8 -*-
"""Versões vigentes da Política de Privacidade e dos Termos de Uso, e a regra do aceite. Sem dependência do resto do app (usado pelo login_required).
Mudou o texto de forma relevante? Suba a versão aqui: todo mundo vê a tela de aceite de novo (se a trava estiver ligada).
LIGAR A TRAVA: variável ACEITE_OBRIGATORIO=1 (desligada por padrão: sem ela o app funciona exatamente como antes).
BANNER DE REVISÃO: enquanto TEXTOS_REVISADOS não for 1, as páginas mostram o aviso "texto em revisão jurídica"."""
import os

VERSOES = {"privacidade": "1.1", "termos": "1.1"}  # 1.1: IA opcional em modo agregado (ver ia_agregada.py) + Termo do piloto


def _ligado(nome):
    return os.environ.get(nome, "").strip().lower() in ("1", "true", "sim", "on")


def aceite_obrigatorio():
    return _ligado("ACEITE_OBRIGATORIO")


def textos_revisados():
    return _ligado("TEXTOS_REVISADOS")


def caminho_liberado_sem_aceite(caminho):
    """Mesmo sem aceitar, a pessoa pode: ler os textos, aceitar, sair, baixar os próprios dados e ver/cancelar uma exclusão em andamento."""
    return caminho.startswith(("/aceite", "/privacidade", "/termos", "/piloto", "/meus-dados", "/exclusao"))


def faltando(db, usuario_id):
    """Documentos cuja versão vigente esta pessoa ainda não aceitou."""
    feitos = {(r["documento"], r["versao"]) for r in db.query_all("SELECT documento, versao FROM aceites WHERE usuario_id = %s", (usuario_id,))}
    return [d for d, v in VERSOES.items() if (d, v) not in feitos]

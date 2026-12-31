# -*- coding: utf-8 -*-
"""Perfis de acesso de quem NÃO administra: Essencial, Completo ou Personalizado.
O administrador escolhe, para cada pessoa, o que ela enxerga. O que não está liberado some do menu E não abre,
nem digitando o endereço. Administradores nunca são limitados por aqui."""

# chave -> (rótulo, o que a pessoa vê, prefixos de endereço). O que NÃO está nesta lista é do Essencial e sempre abre:
# Início, lançar, extrato, alertas, lembretes, Mentor, Mais e a própria barra de atalhos.
GRUPOS = {
    "cartao": ("Cartão de crédito", "Faturas, compras e parcelas", ["/cartao"]),
    "planejamento": ("Planejamento e controle", "Limites por categoria, planejamento mensal e controle", ["/planejamento", "/mensal", "/controle"]),
    "metas": ("Metas", "Objetivos de poupança", ["/metas"]),
    "compras": ("Compras detalhadas", "Lista de compras compartilhada, itens dos cupons do mercado e comparação de preços", ["/compras", "/listas"]),
    "relatorios": ("Relatórios", "Gráficos e totais por período", ["/relatorios"]),
    "recorrentes": ("Lançamentos que se repetem", "Aluguel, salário e outros que acontecem todo mês", ["/lancamentos/recorrentes"]),
    "assistente": ("Assistente financeiro", "Análise do planejamento com IA", ["/mensal/assistente", "/mensal/ia"]),
    "contas": ("Contas a pagar e a receber", "Vencimentos da empresa", ["/contas"]),
    "financeiro": ("Resultado e fluxo de caixa", "Lucro e caixa previsto", ["/financeiro"]),
    "folha": ("Holerite e folha", "Contracheques e dívidas", ["/folha"]),
}
PERFIS = {
    "essencial": ("Essencial", "Início, lançar gastos, extrato, alertas e Mentor. É o mais simples."),
    "completo": ("Completo", "Todas as telas do espaço, como era antes."),
    "personalizado": ("Personalizado", "Essencial + as telas que você marcar."),
}
PADRAO = "essencial"


def normalizar(perfil, telas):
    """Perfil válido e lista de telas válidas (sem repetir). Qualquer coisa estranha vira o padrão mais simples."""
    perfil = perfil if perfil in PERFIS else PADRAO
    limpas = [t for t in dict.fromkeys(telas or []) if t in GRUPOS] if perfil == "personalizado" else []
    return perfil, limpas


def liberadas(perfil, telas):
    """O conjunto de grupos que a pessoa enxerga."""
    perfil, limpas = normalizar(perfil, telas)
    if perfil == "completo":
        return set(GRUPOS)
    return set(limpas)


def grupo_do_caminho(caminho):
    """A que grupo restrito o endereço pertence (o prefixo mais longo), ou None se é do Essencial."""
    c = (caminho or "/").split("?")[0]
    melhor, tam = None, 0
    for chave, (_, _, prefixos) in GRUPOS.items():
        for p in prefixos:
            if (c == p or c.startswith(p + "/")) and len(p) > tam:
                melhor, tam = chave, len(p)
    return melhor


def pode_abrir(papel, perfil, telas, caminho):
    """Administradores e Super Admin abrem tudo. Os demais, o Essencial mais o que foi liberado."""
    if papel != "membro":
        return True
    g = grupo_do_caminho(caminho)
    return g is None or g in liberadas(perfil, telas)


def pode_ver(papel, perfil, telas, chave):
    return papel != "membro" or chave in liberadas(perfil, telas)


def relevantes(tipo_espaco, mod):
    """Grupos que fazem sentido neste espaço (os de empresa só aparecem se o módulo está ligado)."""
    mod = mod or {}
    out = []
    for k in GRUPOS:
        if k == "contas" and not mod.get("contas_pagar_receber"): continue
        if k == "financeiro" and not mod.get("resultado_caixa"): continue
        if k == "folha" and not mod.get("holerite", tipo_espaco != "empresa"): continue
        out.append(k)
    return out


def bloqueadas(papel, perfil, telas, tipo_espaco, mod):
    """O que ESTA pessoa ainda não pode abrir (e existe neste espaço). Administradores: nada."""
    if papel != "membro":
        return []
    lib = liberadas(perfil, telas)
    return [k for k in relevantes(tipo_espaco, mod) if k not in lib]

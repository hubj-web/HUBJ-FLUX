# -*- coding: utf-8 -*-
"""IA em MODO AGREGADO (piloto aprovado). A única coisa que sai do app para a Anthropic:

  * totais por categoria e por mês (e receitas/despesas/saldo do mês), calculados AQUI no servidor;
  * percentuais calculados AQUI (a IA não calcula nada);
  * o texto fixo de uma pergunta da lista PERGUNTAS (nunca texto digitado pela pessoa);
  * a tela atual e o próximo passo da trilha (textos do próprio app, sem dado da pessoa).

NUNCA sai: lançamentos, descrições, observações, nomes de fornecedores, de pessoas, de contas, de cartões,
gastos fixos, metas, documentos, faturas, e-mails, nome do espaço. Só as organizações cujo ADMINISTRADOR ligou
a IA (padrão: desligada) e só com a chave no servidor. Limite: IA_LIMITE_MES usos por mês por espaço.
Não existe envio de conversa/feedback a ninguém."""
from datetime import date

from dateutil.relativedelta import relativedelta

import db
import ia
from config import Config
from mentor_logica import limpar_texto

N_MESES = 6
MAX_CATEGORIAS = 15  # por mês; o resto vira "Outras categorias" (soma)

# O ÚNICO texto de pergunta que vai à IA. Chave estável -> texto.
PERGUNTAS = {
    "onde_foi": "Para onde foi o meu dinheiro neste mês?",
    "mais_pesam": "Quais categorias mais pesam no meu orçamento?",
    "economizar": "Onde posso economizar?",
    "mudou": "Como os meus gastos mudaram nos últimos meses?",
    "saldo": "Como está o meu saldo mês a mês?",
    "numeros": "Explique os meus números",
    "agora": "O que faço agora?",
    "comeco": "Por onde eu começo?",
}
PEDIDO_ANALISE_CHAVE = "__analise__"
PERGUNTAS_CHIPS = ["onde_foi", "economizar", "mudou"]  # as que aparecem no painel do Mentor


def pergunta_por_texto(texto):
    """Devolve a chave se o texto é EXATAMENTE uma pergunta da lista; senão None (texto livre nunca passa)."""
    for k, v in PERGUNTAS.items():
        if texto == v:
            return k
    return None


def _nome_categoria(nome):
    n = limpar_texto(nome, 40)
    return n or "Sem nome"


def _pct(parte, todo):
    return round(100.0 * parte / todo, 1) if todo else 0.0


def contexto(org_id, hoje=None):
    """O JSON exato enviado. Só números e nomes de categoria."""
    hoje = hoje or date.today()
    nomes = {c["id"]: c["nome"] for c in db.listar_categorias(org_id, apenas_ativas=False)}
    meses, soma_cat, soma_desp = [], {}, 0.0
    for i in range(N_MESES - 1, -1, -1):
        mes = (hoje.replace(day=1) - relativedelta(months=i)).strftime("%Y-%m")
        tot = db.totais_mes(org_id, mes)
        por = db.realizado_por_categoria_mes(org_id, mes, incluir_sem_categoria=True)
        linhas = {}
        for cid, v in por.items():
            nome = "Sem categoria" if cid is None else _nome_categoria(nomes.get(cid))
            linhas[nome] = linhas.get(nome, 0.0) + round(v, 2)
        ordenadas = sorted(((k, v) for k, v in linhas.items() if v), key=lambda x: -x[1])
        if len(ordenadas) > MAX_CATEGORIAS:
            resto = round(sum(v for _, v in ordenadas[MAX_CATEGORIAS:]), 2)
            ordenadas = ordenadas[:MAX_CATEGORIAS] + [("Outras categorias", resto)]
        base = sum(v for _, v in ordenadas)
        meses.append({"mes": mes, "receitas": round(tot["receitas"], 2), "despesas": round(tot["despesas"], 2),
                      "saldo": round(tot["receitas"] - tot["despesas"], 2),
                      "categorias": [{"categoria": k, "total": round(v, 2), "percentual_das_despesas": _pct(v, base)} for k, v in ordenadas]})
        for k, v in ordenadas:
            soma_cat[k] = soma_cat.get(k, 0.0) + v
        soma_desp += base
    acum = sorted(soma_cat.items(), key=lambda x: -x[1])
    return {"mes_atual": hoje.strftime("%Y-%m"), "meses": meses,
            "total_no_periodo_por_categoria": [{"categoria": k, "total": round(v, 2), "percentual": _pct(v, soma_desp)} for k, v in acum]}


# ---------- permissão e limite ----------

def mes_chave(hoje=None):
    return (hoje or date.today()).strftime("%Y-%m")


def usos_no_mes(org_id, hoje=None):
    r = db.query_one("SELECT usos FROM ia_uso WHERE organizacao_id = %s AND mes = %s", (org_id, mes_chave(hoje)))
    return r["usos"] if r else 0


def restantes(org_id, hoje=None):
    return max(0, Config.IA_LIMITE_MES - usos_no_mes(org_id, hoje))


def bloqueio(org_id, hoje=None):
    """None se pode usar a IA; senão a mensagem do motivo (sem custo e sem envio)."""
    prefs = db.buscar_preferencias(org_id) or {}
    if not prefs.get("ia_ativa"):
        return "A IA está desligada para este espaço. Só o administrador pode ligar, em Assistente financeiro."
    if not ia.configurada():
        return "A IA ainda não foi ativada no servidor."
    if restantes(org_id, hoje) <= 0:
        return f"O limite de {Config.IA_LIMITE_MES} usos da IA deste mês foi atingido. Ele volta no começo do próximo mês."
    return None


def reservar_uso(org_id, hoje=None):
    """Reserva 1 uso ANTES de chamar (à prova de duas pessoas ao mesmo tempo). False se o limite já foi atingido."""
    r = db.execute("""INSERT INTO ia_uso (organizacao_id, mes, usos) VALUES (%s, %s, 1)
                      ON CONFLICT (organizacao_id, mes) DO UPDATE SET usos = ia_uso.usos + 1 WHERE ia_uso.usos < %s
                      RETURNING usos""", (org_id, mes_chave(hoje), Config.IA_LIMITE_MES))
    return bool(r)


def devolver_uso(org_id, hoje=None):
    db.execute("UPDATE ia_uso SET usos = GREATEST(usos - 1, 0) WHERE organizacao_id = %s AND mes = %s", (org_id, mes_chave(hoje)))


def consultar(org_id, sistema, pergunta_texto, max_tokens=1200, hoje=None):
    """Único caminho até a Anthropic: confere liga/chave/limite, reserva o uso, chama, e devolve o uso se a IA falhar."""
    motivo = bloqueio(org_id, hoje)
    if motivo:
        raise ia.ErroIA(motivo)
    if not reservar_uso(org_id, hoje):
        raise ia.ErroIA(f"O limite de {Config.IA_LIMITE_MES} usos da IA deste mês foi atingido. Ele volta no começo do próximo mês.")
    try:
        return ia.chamar(sistema, [{"role": "user", "content": pergunta_texto}], max_tokens=max_tokens)
    except Exception:
        devolver_uso(org_id, hoje)
        raise

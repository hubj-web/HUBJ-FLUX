# -*- coding: utf-8 -*-
"""Mentor de finanças: preferências de cada pessoa, conversa e contagem de uso mensal."""
from db import execute, query_all, query_one


def preferencias(usuario_id):
    """Sem registro = Mentor LIGADO e boas-vindas ainda não vistas."""
    r = query_one("SELECT ativo, boas_vindas_ok FROM mentor_preferencias WHERE usuario_id = %s", (usuario_id,))
    return {"ativo": r["ativo"], "boas_vindas_ok": r["boas_vindas_ok"]} if r else {"ativo": True, "boas_vindas_ok": False}


def definir_ativo(usuario_id, ativo):
    execute("""INSERT INTO mentor_preferencias (usuario_id, ativo, boas_vindas_ok, atualizado_em) VALUES (%s, %s, true, now())
               ON CONFLICT (usuario_id) DO UPDATE SET ativo = EXCLUDED.ativo, boas_vindas_ok = true, atualizado_em = now()""", (usuario_id, ativo))


def dispensar_boas_vindas(usuario_id):
    execute("""INSERT INTO mentor_preferencias (usuario_id, ativo, boas_vindas_ok) VALUES (%s, true, true)
               ON CONFLICT (usuario_id) DO UPDATE SET boas_vindas_ok = true, atualizado_em = now()""", (usuario_id,))


def listar_mensagens(usuario_id, organizacao_id, limite=30):
    return query_all("""SELECT * FROM (SELECT * FROM mentor_mensagens WHERE usuario_id = %s AND organizacao_id = %s
                        ORDER BY criado_em DESC, id DESC LIMIT %s) t ORDER BY criado_em, id""", (usuario_id, organizacao_id, limite))


def salvar_mensagem(usuario_id, organizacao_id, tipo, texto):
    execute("INSERT INTO mentor_mensagens (usuario_id, organizacao_id, tipo, texto) VALUES (%s, %s, %s, %s)", (usuario_id, organizacao_id, tipo, texto))


def limpar_conversa(usuario_id, organizacao_id):
    execute("DELETE FROM mentor_mensagens WHERE usuario_id = %s AND organizacao_id = %s", (usuario_id, organizacao_id))


def uso_mes(usuario_id, mes):
    r = query_one("SELECT mensagens FROM mentor_uso WHERE usuario_id = %s AND mes = %s", (usuario_id, mes))
    return r["mensagens"] if r else 0


def registrar_uso(usuario_id, mes):
    execute("""INSERT INTO mentor_uso (usuario_id, mes, mensagens) VALUES (%s, %s, 1)
               ON CONFLICT (usuario_id, mes) DO UPDATE SET mensagens = mentor_uso.mensagens + 1""", (usuario_id, mes))


def ultimos_lancamentos(organizacao_id, limite=60):
    """Lançamentos recentes para o Mentor. NÃO traz observação, pessoa, conta bancária nem anexos."""
    return query_all("""SELECT l.data, l.tipo, l.valor, l.descricao, l.parcela_atual, l.parcela_total, c.nome AS categoria_nome
                        FROM lancamentos l LEFT JOIN categorias c ON c.id = l.categoria_id
                        WHERE l.organizacao_id = %s AND l.data >= (current_date - interval '75 days') AND l.fora_do_resultado = false
                        ORDER BY l.data DESC, l.id DESC LIMIT %s""", (organizacao_id, limite))


def compras_cartao_recentes(organizacao_id, limite=60):
    return query_all("""SELECT t.data_iso, t.descricao, t.valor, t.sinal, t.parcela_atual, t.parcela_total, c.nome AS categoria_nome
                        FROM lancamentos_cartao t JOIN faturas f ON f.id = t.fatura_id JOIN cartoes ca ON ca.id = f.cartao_id
                        LEFT JOIN categorias c ON c.id = t.categoria_id
                        WHERE ca.organizacao_id = %s AND t.data_iso >= (current_date - interval '75 days')
                        ORDER BY t.data_iso DESC, t.id DESC LIMIT %s""", (organizacao_id, limite))

# -*- coding: utf-8 -*-
"""Banco das compras detalhadas. Tudo filtrado por organização. Nenhuma função aqui toca em lancamentos nem em faturas:
o vínculo só grava o código do gasto dentro do cupom."""
import db


def listar_cupons(org_id):
    return db.query_all(
        """SELECT c.*, (SELECT COUNT(*) FROM cupom_itens i WHERE i.cupom_id = c.id) AS n_itens
           FROM cupons c WHERE c.organizacao_id = %s AND c.status = 'confirmado' ORDER BY c.data DESC, c.id DESC""", (org_id,))


def buscar_cupom(cupom_id, org_id):
    return db.query_one("SELECT * FROM cupons WHERE id = %s AND organizacao_id = %s", (cupom_id, org_id))


def itens_do_cupom(cupom_id, org_id):
    return db.query_all(
        """SELECT i.* FROM cupom_itens i JOIN cupons c ON c.id = i.cupom_id
           WHERE i.cupom_id = %s AND c.organizacao_id = %s ORDER BY i.posicao, i.id""", (cupom_id, org_id))


def criar_cupom(org_id, usuario_id, estabelecimento, data, total, origem, itens):
    c = db.get_conn()
    with c.cursor() as cur:
        cur.execute("""INSERT INTO cupons (organizacao_id, estabelecimento, data, total, origem, criado_por)
                       VALUES (%s, %s, %s, %s, %s, %s) RETURNING id""", (org_id, estabelecimento, data, total, origem, usuario_id))
        cid = cur.fetchone()["id"]
        for n, it in enumerate(itens):
            cur.execute("""INSERT INTO cupom_itens (cupom_id, posicao, descricao, quantidade, unidade, preco_unitario, total, codigo_barras)
                           VALUES (%s, %s, %s, %s, %s, %s, %s, %s)""",
                        (cid, n, it["descricao"], it["quantidade"], it["unidade"], it["preco_unitario"], it["total"], it["codigo_barras"]))
    c.commit()
    return cid


def excluir_cupom(cupom_id, org_id):
    return db.execute("DELETE FROM cupons WHERE id = %s AND organizacao_id = %s RETURNING id", (cupom_id, org_id))


def sugestoes_vinculo(cupom, org_id):
    """Gastos já existentes perto da data do cupom, ainda sem cupom, do mais próximo em valor para o mais distante."""
    lanc = db.query_all(
        """SELECT l.id, l.data, l.descricao, l.valor FROM lancamentos l
           WHERE l.organizacao_id = %(org)s AND l.tipo = 'despesa' AND l.data BETWEEN %(d)s::date - 3 AND %(d)s::date + 3
             AND NOT EXISTS (SELECT 1 FROM cupons c WHERE c.lancamento_id = l.id)
           ORDER BY ABS(l.valor - %(t)s), l.data LIMIT 8""", {"org": org_id, "d": cupom["data"], "t": cupom["total"]})
    cart = db.query_all(
        """SELECT lc.id, lc.data_iso AS data, lc.descricao, lc.valor, ca.nome AS cartao_nome
           FROM lancamentos_cartao lc JOIN faturas f ON f.id = lc.fatura_id JOIN cartoes ca ON ca.id = f.cartao_id
           WHERE ca.organizacao_id = %(org)s AND lc.sinal = 'D' AND lc.data_iso BETWEEN %(d)s::date - 3 AND %(d)s::date + 3
             AND NOT EXISTS (SELECT 1 FROM cupons c WHERE c.lancamento_cartao_id = lc.id)
           ORDER BY ABS(lc.valor - %(t)s), lc.data_iso LIMIT 8""", {"org": org_id, "d": cupom["data"], "t": cupom["total"]})
    return lanc, cart


def gasto_vinculado(cupom, org_id):
    """O gasto ligado (para mostrar valor e descrição), sempre conferindo a organização."""
    if cupom["lancamento_id"]:
        r = db.query_one("SELECT id, data, descricao, valor FROM lancamentos WHERE id = %s AND organizacao_id = %s", (cupom["lancamento_id"], org_id))
        return ("lancamento", r) if r else (None, None)
    if cupom["lancamento_cartao_id"]:
        r = db.query_one(
            """SELECT lc.id, lc.data_iso AS data, lc.descricao, lc.valor FROM lancamentos_cartao lc JOIN faturas f ON f.id = lc.fatura_id
               JOIN cartoes ca ON ca.id = f.cartao_id WHERE lc.id = %s AND ca.organizacao_id = %s""", (cupom["lancamento_cartao_id"], org_id))
        return ("cartao", r) if r else (None, None)
    return None, None


def vincular(cupom_id, org_id, tipo, alvo_id):
    """Liga o cupom a um gasto existente da MESMA organização. Devolve (ok, motivo)."""
    if tipo == "lancamento":
        alvo = db.query_one("SELECT id FROM lancamentos WHERE id = %s AND organizacao_id = %s AND tipo = 'despesa'", (alvo_id, org_id))
        if not alvo:
            return False, "Gasto não encontrado."
        if db.query_one("SELECT 1 FROM cupons WHERE lancamento_id = %s AND id <> %s", (alvo_id, cupom_id)):
            return False, "Esse gasto já tem outro cupom."
        db.execute("UPDATE cupons SET lancamento_id = %s, lancamento_cartao_id = NULL WHERE id = %s AND organizacao_id = %s", (alvo_id, cupom_id, org_id))
        return True, None
    if tipo == "cartao":
        alvo = db.query_one(
            """SELECT lc.id FROM lancamentos_cartao lc JOIN faturas f ON f.id = lc.fatura_id JOIN cartoes ca ON ca.id = f.cartao_id
               WHERE lc.id = %s AND ca.organizacao_id = %s AND lc.sinal = 'D'""", (alvo_id, org_id))
        if not alvo:
            return False, "Compra do cartão não encontrada."
        if db.query_one("SELECT 1 FROM cupons WHERE lancamento_cartao_id = %s AND id <> %s", (alvo_id, cupom_id)):
            return False, "Essa compra já tem outro cupom."
        db.execute("UPDATE cupons SET lancamento_cartao_id = %s, lancamento_id = NULL WHERE id = %s AND organizacao_id = %s", (alvo_id, cupom_id, org_id))
        return True, None
    return False, "Escolha o gasto."


def desvincular(cupom_id, org_id):
    db.execute("UPDATE cupons SET lancamento_id = NULL, lancamento_cartao_id = NULL WHERE id = %s AND organizacao_id = %s", (cupom_id, org_id))


def cupom_do_gasto(org_id, lancamento_id=None, lancamento_cartao_id=None):
    if lancamento_id:
        return db.query_one("SELECT id FROM cupons WHERE organizacao_id = %s AND lancamento_id = %s", (org_id, lancamento_id))
    return db.query_one("SELECT id FROM cupons WHERE organizacao_id = %s AND lancamento_cartao_id = %s", (org_id, lancamento_cartao_id))


def mapa_grupos(org_id):
    return {r["chave_item"]: r["grupo"] for r in db.query_all("SELECT chave_item, grupo FROM cupom_grupos WHERE organizacao_id = %s", (org_id,))}


def salvar_grupo(org_id, chave, grupo):
    if grupo:
        db.execute("""INSERT INTO cupom_grupos (organizacao_id, chave_item, grupo) VALUES (%s, %s, %s)
                      ON CONFLICT (organizacao_id, chave_item) DO UPDATE SET grupo = EXCLUDED.grupo""", (org_id, chave, grupo))
    else:
        db.execute("DELETE FROM cupom_grupos WHERE organizacao_id = %s AND chave_item = %s", (org_id, chave))

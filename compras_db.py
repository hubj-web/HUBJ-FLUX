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


# ---------- etapa 2: cupom importado (QR code, XML, PDF) entra como RASCUNHO e só vale depois da conferência ----------

def lista_do_espaco(lista_id, org_id):
    return db.query_one("SELECT id, nome, status FROM listas_compras WHERE id = %s AND organizacao_id = %s", (lista_id, org_id)) if lista_id else None


def cupom_pela_chave(org_id, chave):
    return db.query_one("SELECT id, status FROM cupons WHERE organizacao_id = %s AND chave_acesso = %s", (org_id, chave)) if chave else None


def ida_para_cupom(lista_id):
    """A ida a que um cupom dessa lista pertence: a que está em andamento, senão a última. None se a lista nunca foi às compras."""
    if not lista_id:
        return None
    r = db.query_one("""SELECT id FROM lista_idas WHERE lista_id = %s ORDER BY (status = 'em_compra') DESC, numero DESC LIMIT 1""", (lista_id,))
    return r["id"] if r else None


def ida_da_lista(ida_id, lista_id):
    return db.query_one("SELECT id, numero, mercado FROM lista_idas WHERE id = %s AND lista_id = %s", (ida_id, lista_id)) if ida_id and lista_id else None


def ida_do_cupom(cupom):
    return db.query_one("SELECT id, numero, mercado FROM lista_idas WHERE id = %s AND lista_id = %s", (cupom["ida_id"], cupom["lista_id"])) \
        if cupom.get("ida_id") and cupom.get("lista_id") else None


def itens_lista_na_ida(lista_id, org_id, ida_id):
    """Itens da lista com o estado DAQUELA ida (para o aviso lista x nota): pego/nao_encontrado conforme a marcação da ida,
    acrescentado na ida = pego, o resto = pendente."""
    return db.query_all(
        """SELECT i.id, i.descricao,
                  COALESCE(m.estado, CASE WHEN i.fora_da_lista AND i.ida_id = %(ida)s THEN 'pego' ELSE 'pendente' END) AS estado
           FROM lista_itens i JOIN listas_compras l ON l.id = i.lista_id
           LEFT JOIN lista_marcas m ON m.item_id = i.id AND m.ida_id = %(ida)s
           WHERE i.lista_id = %(lista)s AND l.organizacao_id = %(org)s
             AND (NOT i.fora_da_lista OR i.ida_id = %(ida)s)
           ORDER BY i.fora_da_lista, i.posicao, i.id""", {"ida": ida_id, "lista": lista_id, "org": org_id})


def listar_rascunhos(org_id):
    return db.query_all(
        """SELECT c.id, c.estabelecimento, c.data, c.origem, (SELECT COUNT(*) FROM cupom_itens i WHERE i.cupom_id = c.id) AS n_itens
           FROM cupons c WHERE c.organizacao_id = %s AND c.status = 'rascunho' ORDER BY c.criado_em DESC LIMIT 20""", (org_id,))


def criar_rascunho(org_id, usuario_id, nota, lista_id=None, ida_id=None):
    """Grava a nota lida como rascunho (status 'rascunho'). Devolve (cupom_id, ja_existia). A mesma chave não entra duas vezes no espaço."""
    ja = cupom_pela_chave(org_id, nota.get("chave"))
    if ja:
        return ja["id"], True
    c = db.get_conn()
    try:
        with c.cursor() as cur:
            cur.execute("""INSERT INTO cupons (organizacao_id, estabelecimento, data, total, origem, criado_por, lista_id, ida_id, chave_acesso, status)
                           VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, 'rascunho') RETURNING id""",
                        (org_id, nota["estabelecimento"], nota["data"], nota["total"], nota["origem"], usuario_id, lista_id,
                         ida_id or ida_para_cupom(lista_id), nota.get("chave")))
            cid = cur.fetchone()["id"]
            _gravar_itens(cur, cid, nota["itens"])
        c.commit()
    except Exception:
        c.rollback()
        ja = cupom_pela_chave(org_id, nota.get("chave"))
        if ja:  # outra pessoa enviou a mesma nota ao mesmo tempo
            return ja["id"], True
        raise
    return cid, False


def _gravar_itens(cur, cid, itens):
    for n, it in enumerate(itens):
        cur.execute("""INSERT INTO cupom_itens (cupom_id, posicao, descricao, quantidade, unidade, preco_unitario, total, codigo_barras)
                       VALUES (%s, %s, %s, %s, %s, %s, %s, %s)""",
                    (cid, n, it["descricao"], it["quantidade"], it["unidade"], it["preco_unitario"], it["total"], it.get("codigo_barras")))


def confirmar_rascunho(cupom_id, org_id, estabelecimento, data, total, itens, lista_id):
    """Troca os itens pelos conferidos e marca como confirmado. Só funciona em rascunho do próprio espaço."""
    c = db.get_conn()
    with c.cursor() as cur:
        cur.execute("""UPDATE cupons SET estabelecimento = %s, data = %s, total = %s, lista_id = %s,
                              ida_id = CASE WHEN lista_id IS NOT DISTINCT FROM %s THEN COALESCE(ida_id, %s) ELSE %s END, status = 'confirmado'
                       WHERE id = %s AND organizacao_id = %s AND status = 'rascunho' RETURNING id""",
                    (estabelecimento, data, total, lista_id, lista_id, ida_para_cupom(lista_id), ida_para_cupom(lista_id), cupom_id, org_id))
        if not cur.fetchone():
            c.rollback()
            return False
        cur.execute("DELETE FROM cupom_itens WHERE cupom_id = %s", (cupom_id,))
        _gravar_itens(cur, cupom_id, itens)
    c.commit()
    return True


def descartar_rascunho(cupom_id, org_id):
    return db.execute("DELETE FROM cupons WHERE id = %s AND organizacao_id = %s AND status = 'rascunho' RETURNING id", (cupom_id, org_id))


def cupons_da_lista(lista_id, org_id):
    return db.query_all("SELECT id, ida_id, estabelecimento, data, total, status FROM cupons WHERE lista_id = %s AND organizacao_id = %s ORDER BY id", (lista_id, org_id))

# -*- coding: utf-8 -*-
"""Banco da lista de compras compartilhada. Tudo filtrado por organização. Não toca em lançamentos."""
import db
from compras_logica import chave_item


def listar(org_id):
    return db.query_all(
        """SELECT l.*, u.nome AS comprador_nome,
                  (SELECT COUNT(*) FROM lista_itens i WHERE i.lista_id = l.id) AS n_itens,
                  (SELECT COUNT(*) FROM lista_itens i WHERE i.lista_id = l.id AND i.estado <> 'pendente') AS n_marcados
           FROM listas_compras l LEFT JOIN usuarios u ON u.id = l.comprador_id
           WHERE l.organizacao_id = %s ORDER BY (l.status IN ('aberta','em_compra')) DESC, l.criado_em DESC LIMIT 100""", (org_id,))


def buscar(lista_id, org_id):
    return db.query_one(
        """SELECT l.*, u.nome AS comprador_nome FROM listas_compras l LEFT JOIN usuarios u ON u.id = l.comprador_id
           WHERE l.id = %s AND l.organizacao_id = %s""", (lista_id, org_id))


def itens(lista_id, org_id):
    return db.query_all(
        """SELECT i.* FROM lista_itens i JOIN listas_compras l ON l.id = i.lista_id
           WHERE i.lista_id = %s AND l.organizacao_id = %s ORDER BY i.fora_da_lista, i.posicao, i.id""", (lista_id, org_id))


def criar(org_id, usuario_id, nome, mercado, descricoes):
    c = db.get_conn()
    with c.cursor() as cur:
        cur.execute("INSERT INTO listas_compras (organizacao_id, nome, mercado, criado_por) VALUES (%s, %s, %s, %s) RETURNING id", (org_id, nome, mercado or None, usuario_id))
        lid = cur.fetchone()["id"]
        _inserir(cur, lid, descricoes, 0, False)
    c.commit()
    return lid


def _inserir(cur, lista_id, descricoes, ini, fora):
    vistos = set()
    n = 0
    for d in descricoes:
        d = (d or "").strip()[:160]
        ch = chave_item(d)
        if not d or not ch or ch in vistos:
            continue
        vistos.add(ch)
        cur.execute("INSERT INTO lista_itens (lista_id, posicao, descricao, chave_item, fora_da_lista) VALUES (%s, %s, %s, %s, %s)", (lista_id, ini + n, d, ch, fora))
        n += 1
    return n


def adicionar_itens(lista_id, org_id, descricoes, fora=False):
    """Só em lista aberta (planejando) ou em compra (item fora da lista). Evita repetir o mesmo item."""
    l = buscar(lista_id, org_id)
    if not l or l["status"] not in ("aberta", "em_compra"):
        return 0
    existentes = {r["chave_item"] for r in itens(lista_id, org_id)}
    novas = [d for d in descricoes if chave_item(d) not in existentes]
    c = db.get_conn()
    with c.cursor() as cur:
        cur.execute("SELECT COALESCE(MAX(posicao), -1) + 1 AS p FROM lista_itens WHERE lista_id = %s", (lista_id,))
        n = _inserir(cur, lista_id, novas, cur.fetchone()["p"], fora or l["status"] == "em_compra")
    c.commit()
    return n


def remover_item(item_id, lista_id, org_id):
    return db.execute(
        """DELETE FROM lista_itens WHERE id = %s AND lista_id = %s AND lista_id IN
           (SELECT id FROM listas_compras WHERE id = %s AND organizacao_id = %s AND status = 'aberta') RETURNING id""", (item_id, lista_id, lista_id, org_id))


def assumir(lista_id, org_id, usuario_id):
    """Atômico: só uma pessoa assume. Devolve a linha se conseguiu."""
    return db.execute(
        """UPDATE listas_compras SET status = 'em_compra', comprador_id = %s, assumida_em = now()
           WHERE id = %s AND organizacao_id = %s AND status = 'aberta' RETURNING id""", (usuario_id, lista_id, org_id))


def soltar(lista_id, org_id):
    return db.execute(
        """UPDATE listas_compras SET status = 'aberta', comprador_id = NULL, assumida_em = NULL
           WHERE id = %s AND organizacao_id = %s AND status = 'em_compra' RETURNING id""", (lista_id, org_id))


def marcar(item_id, lista_id, org_id, usuario_id, estado):
    """Só na lista em compra. 'pendente' desfaz a marca."""
    return db.execute(
        """UPDATE lista_itens SET estado = %s, marcado_por = %s, marcado_em = CASE WHEN %s = 'pendente' THEN NULL ELSE now() END
           WHERE id = %s AND lista_id = %s AND lista_id IN
           (SELECT id FROM listas_compras WHERE id = %s AND organizacao_id = %s AND status = 'em_compra' AND comprador_id = %s) RETURNING id""",
        (estado, usuario_id, estado, item_id, lista_id, lista_id, org_id, usuario_id))


def finalizar(lista_id, org_id, usuario_id):
    return db.execute(
        """UPDATE listas_compras SET status = 'finalizada', finalizada_em = now()
           WHERE id = %s AND organizacao_id = %s AND status = 'em_compra' AND comprador_id = %s RETURNING id""", (lista_id, org_id, usuario_id))


def cancelar(lista_id, org_id):
    return db.execute(
        """UPDATE listas_compras SET status = 'cancelada' WHERE id = %s AND organizacao_id = %s AND status IN ('aberta','em_compra') RETURNING id""", (lista_id, org_id))


def sugestoes(org_id):
    """Itens de compras já confirmadas: a última compra e os que mais se repetem. Só dados do próprio espaço."""
    ultima = db.query_one("SELECT id FROM cupons WHERE organizacao_id = %s AND status = 'confirmado' ORDER BY data DESC, id DESC LIMIT 1", (org_id,))
    ult = []
    if ultima:
        ult = [r["descricao"] for r in db.query_all("SELECT descricao FROM cupom_itens WHERE cupom_id = %s ORDER BY posicao LIMIT 60", (ultima["id"],))]
    freq = db.query_all(
        """SELECT MIN(i.descricao) AS descricao, COUNT(DISTINCT c.id) AS vezes FROM cupom_itens i JOIN cupons c ON c.id = i.cupom_id
           WHERE c.organizacao_id = %s AND c.status = 'confirmado' GROUP BY regexp_replace(lower(i.descricao), '[^a-z0-9]+', ' ', 'g')
           HAVING COUNT(DISTINCT c.id) >= 2 ORDER BY vezes DESC, 1 LIMIT 30""", (org_id,))
    return ult, [r["descricao"] for r in freq]


def itens_para_repetir(org_id, cupom_id=None):
    ult, _ = sugestoes(org_id)
    return ult

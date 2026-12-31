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
        """SELECT i.*, ida.numero AS ida_numero, ida.mercado AS ida_mercado FROM lista_itens i JOIN listas_compras l ON l.id = i.lista_id
           LEFT JOIN lista_idas ida ON ida.id = i.ida_id
           WHERE i.lista_id = %s AND l.organizacao_id = %s ORDER BY i.fora_da_lista, i.posicao, i.id""", (lista_id, org_id))


def criar(org_id, usuario_id, nome, mercado, descricoes):
    c = db.get_conn()
    with c.cursor() as cur:
        cur.execute("INSERT INTO listas_compras (organizacao_id, nome, mercado, criado_por) VALUES (%s, %s, %s, %s) RETURNING id", (org_id, nome, mercado or None, usuario_id))
        lid = cur.fetchone()["id"]
        _inserir(cur, lid, descricoes, 0, False)
    c.commit()
    return lid


UNIDADES = ("un", "kg", "g", "l", "ml")


def item_novo(descricao, quantidade=None, unidade="un", observacao=None):
    """Normaliza um item da lista: quantidade > 0 (padrão 1), unidade da lista fechada (padrão un), observação opcional (marca ou outra informação)."""
    from decimal import Decimal
    from compras_logica import valor_br
    q = valor_br(quantidade) if quantidade not in (None, "") else Decimal(1)
    if q is None or q <= 0 or q > 99999:
        q = Decimal(1)
    u = (unidade or "un").strip().lower()
    return {"descricao": (descricao or "").strip()[:160], "quantidade": q.quantize(Decimal("0.001")),
            "unidade": u if u in UNIDADES else "un", "observacao": ((observacao or "").strip()[:160] or None)}


def _inserir(cur, lista_id, itens_novos, ini, fora, ida_id=None):
    vistos = set()
    n = 0
    for it in itens_novos:
        it = item_novo(it) if isinstance(it, str) else it
        d = it["descricao"]
        ch = chave_item(d)
        if not d or not ch or ch in vistos:
            continue
        vistos.add(ch)
        cur.execute("""INSERT INTO lista_itens (lista_id, posicao, descricao, quantidade, unidade, observacao, chave_item, fora_da_lista, ida_id)
                       VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s)""", (lista_id, ini + n, d, it["quantidade"], it["unidade"], it["observacao"], ch, fora, ida_id if fora else None))
        n += 1
    return n


def editar_item(item_id, lista_id, org_id, quantidade, unidade, observacao):
    """Quantidade, unidade e observação: na lista aberta (planejando). Devolve a linha se mudou."""
    it = item_novo("x", quantidade, unidade, observacao)
    return db.execute(
        """UPDATE lista_itens SET quantidade = %s, unidade = %s, observacao = %s WHERE id = %s AND lista_id = %s AND lista_id IN
           (SELECT id FROM listas_compras WHERE id = %s AND organizacao_id = %s AND status = 'aberta') RETURNING id""",
        (it["quantidade"], it["unidade"], it["observacao"], item_id, lista_id, lista_id, org_id))


def adicionar_itens(lista_id, org_id, descricoes, fora=False):
    """Só em lista aberta (planejando) ou em compra (item fora da lista). Evita repetir o mesmo item."""
    l = buscar(lista_id, org_id)
    if not l or l["status"] not in ("aberta", "em_compra"):
        return 0
    existentes = {r["chave_item"] for r in itens(lista_id, org_id)}
    novas = [d for d in (item_novo(x) if isinstance(x, str) else x for x in descricoes) if chave_item(d["descricao"]) not in existentes]
    c = db.get_conn()
    with c.cursor() as cur:
        cur.execute("SELECT COALESCE(MAX(posicao), -1) + 1 AS p FROM lista_itens WHERE lista_id = %s", (lista_id,))
        p = cur.fetchone()["p"]
        ida = ida_atual(lista_id) if l["status"] == "em_compra" else None
        n = _inserir(cur, lista_id, novas, p, fora or l["status"] == "em_compra", ida["id"] if ida else None)
    c.commit()
    return n


def remover_item(item_id, lista_id, org_id):
    return db.execute(
        """DELETE FROM lista_itens WHERE id = %s AND lista_id = %s AND lista_id IN
           (SELECT id FROM listas_compras WHERE id = %s AND organizacao_id = %s AND status = 'aberta') RETURNING id""", (item_id, lista_id, lista_id, org_id))


def ida_atual(lista_id):
    return db.query_one("SELECT * FROM lista_idas WHERE lista_id = %s AND status = 'em_compra'", (lista_id,))


def assumir(lista_id, org_id, usuario_id, mercado=None):
    """Atômico: só uma pessoa assume, e só há uma ida em andamento por lista. Abre a ida seguinte (1, 2, 3...).
    O que não foi pego em idas anteriores volta a ficar pendente para esta ida (o histórico fica em lista_marcas)."""
    c = db.get_conn()
    with c.cursor() as cur:
        cur.execute("""UPDATE listas_compras SET status = 'em_compra', comprador_id = %s, assumida_em = now()
                       WHERE id = %s AND organizacao_id = %s AND status = 'aberta' RETURNING id, mercado""", (usuario_id, lista_id, org_id))
        l = cur.fetchone()
        if not l:
            c.rollback()
            return None
        cur.execute("SELECT COALESCE(MAX(numero), 0) + 1 AS n FROM lista_idas WHERE lista_id = %s", (lista_id,))
        num = cur.fetchone()["n"]
        cur.execute("""INSERT INTO lista_idas (lista_id, numero, mercado, comprador_id) VALUES (%s, %s, %s, %s) RETURNING id""",
                    (lista_id, num, (mercado or "").strip()[:120] or l["mercado"], usuario_id))
        ida = cur.fetchone()["id"]
        cur.execute("""UPDATE lista_itens SET estado = 'pendente', marcado_por = NULL, marcado_em = NULL, ida_id = NULL
                       WHERE lista_id = %s AND estado = 'nao_encontrado' AND levado_para_lista_id IS NULL""", (lista_id,))
    c.commit()
    return ida


def soltar(lista_id, org_id):
    """Libera a compra: encerra a ida em andamento (as marcações ficam) e a lista volta a ficar aberta para outra ida."""
    return _fechar_ida(lista_id, org_id, None, forcar_aberta=True)


def marcar(item_id, lista_id, org_id, usuario_id, estado):
    """Só na lista em compra, só o comprador da ida. 'pendente' desfaz a marca. Guarda em qual ida o item foi marcado."""
    ida = ida_atual(lista_id)
    if not ida or ida["comprador_id"] != usuario_id:
        return None
    feito = db.execute(
        """UPDATE lista_itens SET estado = %s, marcado_por = %s, marcado_em = CASE WHEN %s = 'pendente' THEN NULL ELSE now() END,
                  ida_id = CASE WHEN %s = 'pendente' AND NOT fora_da_lista THEN NULL ELSE %s END
           WHERE id = %s AND lista_id = %s AND lista_id IN
           (SELECT id FROM listas_compras WHERE id = %s AND organizacao_id = %s AND status = 'em_compra' AND comprador_id = %s) RETURNING id""",
        (estado, usuario_id, estado, estado, ida["id"], item_id, lista_id, lista_id, org_id, usuario_id))
    if feito:
        if estado == "pendente":
            db.execute("DELETE FROM lista_marcas WHERE ida_id = %s AND item_id = %s", (ida["id"], item_id))
        else:
            db.execute("""INSERT INTO lista_marcas (ida_id, item_id, estado, marcado_por) VALUES (%s, %s, %s, %s)
                          ON CONFLICT (ida_id, item_id) DO UPDATE SET estado = EXCLUDED.estado, marcado_por = EXCLUDED.marcado_por, marcado_em = now()""",
                       (ida["id"], item_id, estado, usuario_id))
    return feito


def _fechar_ida(lista_id, org_id, usuario_id, forcar_aberta=False):
    """Fecha a ida em andamento. Sem nada pendente, a lista termina ('finalizada'); com pendentes, volta a 'aberta' para a próxima ida.
    usuario_id: só o comprador fecha (None = liberar pelo administrador). Devolve 'finalizada', 'aberta' ou None."""
    c = db.get_conn()
    with c.cursor() as cur:
        cond = "AND comprador_id = %s" if usuario_id else ""
        args = (lista_id, org_id, usuario_id) if usuario_id else (lista_id, org_id)
        cur.execute(f"SELECT id FROM listas_compras WHERE id = %s AND organizacao_id = %s AND status = 'em_compra' {cond} FOR UPDATE", args)
        if not cur.fetchone():
            c.rollback()
            return None
        cur.execute("UPDATE lista_idas SET status = 'finalizada', finalizada_em = now() WHERE lista_id = %s AND status = 'em_compra'", (lista_id,))
        cur.execute("SELECT COUNT(*) AS n FROM lista_itens WHERE lista_id = %s AND estado <> 'pego' AND levado_para_lista_id IS NULL AND NOT fora_da_lista", (lista_id,))
        falta = cur.fetchone()["n"]
        if falta == 0 and not forcar_aberta:
            cur.execute("UPDATE listas_compras SET status = 'finalizada', finalizada_em = now() WHERE id = %s", (lista_id,))
            r = "finalizada"
        else:
            cur.execute("UPDATE listas_compras SET status = 'aberta', comprador_id = NULL, assumida_em = NULL WHERE id = %s", (lista_id,))
            r = "aberta"
    c.commit()
    return r


def finalizar(lista_id, org_id, usuario_id):
    """O comprador termina a ida."""
    return _fechar_ida(lista_id, org_id, usuario_id)


def encerrar(lista_id, org_id):
    """Encerra a lista (sem ida em andamento), mesmo com itens pendentes: eles podem ir para a próxima lista."""
    return db.execute(
        """UPDATE listas_compras SET status = 'finalizada', finalizada_em = now() WHERE id = %s AND organizacao_id = %s AND status = 'aberta' RETURNING id""",
        (lista_id, org_id))


def cancelar(lista_id, org_id):
    db.execute("UPDATE lista_idas SET status = 'finalizada', finalizada_em = now() WHERE lista_id = %s AND status = 'em_compra' AND lista_id IN (SELECT id FROM listas_compras WHERE organizacao_id = %s)", (lista_id, org_id))
    return db.execute(
        """UPDATE listas_compras SET status = 'cancelada' WHERE id = %s AND organizacao_id = %s AND status IN ('aberta','em_compra') RETURNING id""", (lista_id, org_id))


def idas(lista_id, org_id):
    """As idas da lista, com o que foi pego da lista, o que foi acrescentado e o que não foi encontrado em cada uma."""
    return db.query_all(
        """SELECT ida.*, u.nome AS comprador_nome,
                  (SELECT COUNT(*) FROM lista_marcas m JOIN lista_itens it ON it.id = m.item_id WHERE m.ida_id = ida.id AND m.estado = 'pego' AND NOT it.fora_da_lista) AS pegos_lista,
                  (SELECT COUNT(*) FROM lista_itens it WHERE it.ida_id = ida.id AND it.fora_da_lista) AS acrescentados,
                  (SELECT COUNT(*) FROM lista_marcas m WHERE m.ida_id = ida.id AND m.estado = 'nao_encontrado') AS nao_encontrados
           FROM lista_idas ida JOIN listas_compras l ON l.id = ida.lista_id LEFT JOIN usuarios u ON u.id = ida.comprador_id
           WHERE ida.lista_id = %s AND l.organizacao_id = %s ORDER BY ida.numero""", (lista_id, org_id))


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


def pendentes_para_levar(lista_id, org_id):
    """O que era da lista e não foi comprado (sem marca ou não encontrado) e ainda não foi levado para outra lista.
    Itens acrescentados na hora não contam: foram decididos no próprio mercado."""
    return db.query_all(
        """SELECT i.* FROM lista_itens i JOIN listas_compras l ON l.id = i.lista_id
           WHERE i.lista_id = %s AND l.organizacao_id = %s AND i.estado <> 'pego' AND i.levado_para_lista_id IS NULL AND NOT i.fora_da_lista
           ORDER BY i.fora_da_lista, i.posicao, i.id""", (lista_id, org_id))


def listas_abertas(org_id, exceto=None):
    return db.query_all("SELECT id, nome, mercado FROM listas_compras WHERE organizacao_id = %s AND status = 'aberta' AND id <> %s ORDER BY criado_em DESC LIMIT 30",
                        (org_id, exceto or 0))


def levar_pendentes(lista_id, org_id, usuario_id, destino_id=None, mercado=None):
    """Passa o que não foi comprado de uma lista FINALIZADA para outra lista: uma nova (ligada à de origem, para outro mercado)
    ou uma lista aberta do mesmo espaço. Copia quantidade, unidade e observação; marca na origem para onde cada item foi.
    Devolve (lista_destino_id, n_itens) ou (None, 0)."""
    origem = buscar(lista_id, org_id)
    if not origem or origem["status"] != "finalizada":
        return None, 0
    pend = pendentes_para_levar(lista_id, org_id)
    if not pend:
        return None, 0
    c = db.get_conn()
    with c.cursor() as cur:
        if destino_id:
            cur.execute("SELECT id FROM listas_compras WHERE id = %s AND organizacao_id = %s AND status = 'aberta' FOR UPDATE", (destino_id, org_id))
            if not cur.fetchone():
                c.rollback()
                return None, 0
            did = destino_id
        else:
            nome = (origem["nome"][:64] + " · continuação")[:80]
            cur.execute("""INSERT INTO listas_compras (organizacao_id, nome, mercado, criado_por, lista_origem_id)
                           VALUES (%s, %s, %s, %s, %s) RETURNING id""", (org_id, nome, (mercado or "").strip()[:120] or None, usuario_id, lista_id))
            did = cur.fetchone()["id"]
        cur.execute("SELECT chave_item FROM lista_itens WHERE lista_id = %s", (did,))
        ja = {r["chave_item"] for r in cur.fetchall()}
        cur.execute("SELECT COALESCE(MAX(posicao), -1) + 1 AS p FROM lista_itens WHERE lista_id = %s", (did,))
        pos = cur.fetchone()["p"]
        novos = [{"descricao": i["descricao"], "quantidade": i["quantidade"], "unidade": i["unidade"], "observacao": i.get("observacao")}
                 for i in pend if i["chave_item"] not in ja]
        n = _inserir(cur, did, novos, pos, False)
        cur.execute("""UPDATE lista_itens SET levado_para_lista_id = %s WHERE id = ANY(%s) AND lista_id = %s AND levado_para_lista_id IS NULL""",
                    (did, [i["id"] for i in pend], lista_id))
    c.commit()
    return did, n


def continuacoes(lista_id, org_id):
    return db.query_all("SELECT id, nome, status, mercado FROM listas_compras WHERE lista_origem_id = %s AND organizacao_id = %s ORDER BY id", (lista_id, org_id))

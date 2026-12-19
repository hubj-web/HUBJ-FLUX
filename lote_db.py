# -*- coding: utf-8 -*-
"""Categorização em lote (Ticket 5). Só muda categoria e "para quem" (destino). Valor, data e parcela nunca são tocados.

Cada item é identificado por uma chave: "c:<id>" (compra de cartão) ou "l:<id>" (lançamento do Extrato).
A prévia calcula tudo (quantidade, soma, efeito Família x empresa) e embute o resultado numa trava ("esperado");
na confirmação o servidor recalcula e, se algo for diferente do que a pessoa viu, NADA é gravado."""
import hashlib
import json
import re

import db

_PASSAGEM = "COALESCE(lc.tipo, '') NOT IN ('SALDO_ANTERIOR', 'PAGAMENTO')"
ORIGENS = {"cartao": "Compras do cartão", "extrato": "Lançamentos do Extrato"}


def chave_estab(descricao):
    """Mesmo estabelecimento = mesma descrição, sem caixa, sem espaços repetidos e sem a marca de parcela no fim."""
    d = " ".join((descricao or "").upper().split())
    d = re.sub(r"\s*\b\d{1,2}\s*(/|DE)\s*\d{1,2}\s*$", "", d)
    return d.strip() or "(SEM DESCRIÇÃO)"


def meses(org, origem):
    if origem == "extrato":
        rows = db.query_all("SELECT DISTINCT to_char(data, 'YYYY-MM') AS m FROM lancamentos WHERE organizacao_id = %s ORDER BY m DESC", (org,))
    else:
        rows = db.query_all("SELECT DISTINCT f.mes_referencia AS m FROM faturas f JOIN cartoes c ON c.id = f.cartao_id WHERE c.organizacao_id = %s ORDER BY m DESC", (org,))
    return [r["m"] for r in rows if r["m"]]


def _sql_cartao(extra=""):
    return ("""SELECT 'c:' || lc.id AS chave, 'cartao' AS origem, lc.id, lc.data_iso AS data, lc.descricao, lc.valor,
                      CASE WHEN lc.sinal = 'D' THEN 'despesa' ELSE 'credito' END AS tipo,
                      CASE WHEN lc.sinal = 'D' THEN lc.valor ELSE -lc.valor END AS valor_liq,
                      lc.categoria_id, cat.nome AS categoria_nome, lc.destino_empresa_id AS destino_id, en.nome AS destino_nome,
                      lc.parcela_atual, lc.parcela_total, c.nome AS conta_nome, f.mes_referencia AS mes
               FROM lancamentos_cartao lc JOIN faturas f ON f.id = lc.fatura_id JOIN cartoes c ON c.id = f.cartao_id
               LEFT JOIN categorias cat ON cat.id = lc.categoria_id LEFT JOIN empresas en ON en.id = lc.destino_empresa_id
               WHERE c.organizacao_id = %(org)s AND """ + _PASSAGEM + extra)


def _sql_extrato(extra=""):
    return ("""SELECT 'l:' || l.id AS chave, 'extrato' AS origem, l.id, l.data, l.descricao, l.valor, l.tipo,
                      CASE WHEN l.tipo = 'despesa' THEN l.valor ELSE -l.valor END AS valor_liq,
                      l.categoria_id, cat.nome AS categoria_nome, l.destino_empresa_id AS destino_id, en.nome AS destino_nome,
                      NULL::int AS parcela_atual, NULL::int AS parcela_total, COALESCE(cb.nome, '') AS conta_nome, to_char(l.data, 'YYYY-MM') AS mes
               FROM lancamentos l LEFT JOIN categorias cat ON cat.id = l.categoria_id LEFT JOIN empresas en ON en.id = l.destino_empresa_id
               LEFT JOIN contas_bancarias cb ON cb.id = l.conta_bancaria_id
               WHERE l.organizacao_id = %(org)s AND l.tipo IN ('receita', 'despesa') AND l.transferencia_id IS NULL
                 AND l.cartao_id IS NULL AND NOT l.fora_do_resultado""" + extra)


def listar(org, origem, mes, filtro="todas", busca=""):
    p = {"org": org, "mes": mes}
    if origem == "extrato":
        sql = _sql_extrato(" AND to_char(l.data, 'YYYY-MM') = %(mes)s")
        col, dcol = "l", "l.data"
    else:
        sql = _sql_cartao(" AND f.mes_referencia = %(mes)s")
        col, dcol = "lc", "lc.data_iso"
    if filtro == "sem":
        sql += f" AND {col}.categoria_id IS NULL"
    elif filtro == "outros":
        sql += f" AND (cat.nome = 'Outros' OR {col}.categoria_id IS NULL)"
    elif filtro == "empresa":
        sql += f" AND {col}.destino_empresa_id IS NOT NULL"
    if busca:
        sql += f" AND {col}.descricao ILIKE %(busca)s"
        p["busca"] = f"%{busca}%"
    rows = db.query_all(sql + f" ORDER BY {col}.descricao, {dcol}, {col}.id", p)
    for r in rows:
        r["estab"] = chave_estab(r["descricao"])
    return rows


def carregar(org, chaves):
    """Os itens pedidos, relidos do banco (e só da organização). Chave inexistente/de outra organização simplesmente não vem."""
    cs = [int(k[2:]) for k in chaves if k.startswith("c:") and k[2:].isdigit()]
    ls = [int(k[2:]) for k in chaves if k.startswith("l:") and k[2:].isdigit()]
    out = {}
    if cs:
        for r in db.query_all(_sql_cartao(" AND lc.id = ANY(%(ids)s)"), {"org": org, "ids": cs}):
            out[r["chave"]] = r
    if ls:
        for r in db.query_all(_sql_extrato(" AND l.id = ANY(%(ids)s)"), {"org": org, "ids": ls}):
            out[r["chave"]] = r
    return out


def _r2(v):
    return round(float(v or 0), 2)


def plano(org, chaves, cat_txt, dest_txt):
    """cat_txt: '' (manter) ou id da categoria. dest_txt: '' (manter), 'familia' ou id da empresa.
    Devolve {"erro": texto} ou {"itens", "esperado", ...}. Não grava nada."""
    chaves = sorted(set(chaves))
    if not chaves:
        return {"erro": "Marque pelo menos uma linha."}
    itens = carregar(org, chaves)
    if len(itens) != len(chaves):
        return {"erro": "Alguma linha marcada não existe mais (ou não é sua). Volte e marque de novo."}
    nova_cat = None
    if cat_txt not in (None, ""):
        cats = {str(c["id"]): c for c in db.listar_categorias(org)}
        if str(cat_txt) not in cats:
            return {"erro": "Categoria inválida."}
        nova_cat = cats[str(cat_txt)]
    modo_dest, novo_dest = "manter", None
    if dest_txt not in (None, ""):
        ids = db.empresas_ids(org)
        if dest_txt == "familia":
            modo_dest = "familia"
        else:
            try:
                eid = int(dest_txt)
            except (TypeError, ValueError):
                return {"erro": "Destino inválido."}
            if eid not in ids:
                return {"erro": "Essa empresa não está disponível neste espaço (o módulo Pessoa + Empresa precisa estar ligado)."}
            modo_dest, novo_dest = "empresa", eid
    if nova_cat is None and modo_dest == "manter":
        return {"erro": "Escolha uma categoria e/ou o “Para quem” — senão não há o que mudar."}
    mudancas, fam_a = [], 0.0
    fam_d = emp_a = emp_d = 0.0
    soma_desp = soma_rec = 0.0
    delta_mes = {}
    for k in chaves:
        it = itens[k]
        v = float(it["valor_liq"])
        if it["tipo"] == "receita":
            soma_rec += float(it["valor"])
        else:
            soma_desp += v
        cat_depois = nova_cat["id"] if nova_cat else it["categoria_id"]
        dest_depois = it["destino_id"] if modo_dest == "manter" else novo_dest
        if nova_cat is not None:
            tipo_cat = nova_cat["tipo"]
            if it["tipo"] == "receita" and tipo_cat not in ("receita", "ambos"):
                return {"erro": f"A categoria “{nova_cat['nome']}” é de despesa e a linha “{it['descricao']}” é uma receita. Nada foi alterado."}
            if it["tipo"] != "receita" and tipo_cat not in ("despesa", "ambos"):
                return {"erro": f"A categoria “{nova_cat['nome']}” é de receita e a linha “{it['descricao']}” é uma despesa. Nada foi alterado."}
        if it["tipo"] == "receita" and modo_dest == "empresa":
            return {"erro": f"A linha “{it['descricao']}” é uma receita: só despesas podem ser marcadas como de uma empresa. Nada foi alterado."}
        if it["tipo"] != "receita":
            if it["destino_id"] is None: fam_a += v
            else: emp_a += v
            if dest_depois is None: fam_d += v
            else: emp_d += v
            delta_mes[it["mes"]] = delta_mes.get(it["mes"], 0.0) + ((v if dest_depois is None else 0.0) - (v if it["destino_id"] is None else 0.0))
        if cat_depois != it["categoria_id"] or dest_depois != it["destino_id"]:
            mudancas.append({"chave": k, "cat": cat_depois, "dest": dest_depois})
    if not mudancas:
        return {"erro": "As linhas marcadas já estão exatamente assim. Nada a mudar."}
    meses_ef = {}
    for m_, dl in sorted(delta_mes.items()):
        a_ = _r2(sum(db.realizado_por_categoria_mes(org, m_, True).values()))
        meses_ef[m_] = [a_, _r2(a_ + dl)]
    antes = hashlib.sha1(json.dumps([[k, itens[k]["categoria_id"], itens[k]["destino_id"], _r2(itens[k]["valor"])] for k in chaves]).encode()).hexdigest()[:16]
    esperado = {"itens": chaves, "cat": nova_cat["id"] if nova_cat else None, "dest": modo_dest, "dest_id": novo_dest,
                "n": len(chaves), "muda": len(mudancas), "soma_desp": _r2(soma_desp), "soma_rec": _r2(soma_rec),
                "fam_antes": _r2(fam_a), "fam_depois": _r2(fam_d), "emp_antes": _r2(emp_a), "emp_depois": _r2(emp_d), "meses": meses_ef, "antes": antes}
    return {"itens": [itens[k] for k in chaves], "mudancas": mudancas, "esperado": esperado, "nova_cat": nova_cat,
            "modo_dest": modo_dest, "novo_dest": novo_dest}


def trava(esperado):
    return json.dumps(esperado, sort_keys=True, separators=(",", ":"), ensure_ascii=False)


_IMUT_C = "SELECT id, fatura_id, data_iso, descricao, cidade, valor, sinal, parcela_atual, parcela_total, parcelada, tipo, pessoa_id, nao_projetar FROM lancamentos_cartao WHERE id = ANY(%s) ORDER BY id"
_IMUT_L = ("SELECT id, data, descricao, valor, tipo, conta_bancaria_id, forma_pagamento_id, parcela_atual, parcela_total, pessoa_id, observacao, transferencia_id, fatura_mes "
           "FROM lancamentos WHERE id = ANY(%s) ORDER BY id")


def _imutaveis(cur, chaves):
    cs = [int(k[2:]) for k in chaves if k.startswith("c:")]
    ls = [int(k[2:]) for k in chaves if k.startswith("l:")]
    out = []
    for sql, ids in ((_IMUT_C, cs), (_IMUT_L, ls)):
        if ids:
            cur.execute(sql, (ids,))
            out.append([[str(v) for v in r.values()] for r in cur.fetchall()])
    return json.dumps(out)


def aplicar(org, pl):
    """Grava numa transação só. Confere no fim: quantas linhas mudaram, que valor/data/parcela ficaram iguais e que o efeito
    Família x empresa é o da prévia. Qualquer diferença desfaz tudo. Devolve (ok, texto)."""
    e = pl["esperado"]
    conn = db.get_conn()
    try:
        with conn.cursor() as cur:
            antes = _imutaveis(cur, e["itens"])
            for m in pl["mudancas"]:
                tabela = "lancamentos_cartao" if m["chave"].startswith("c:") else "lancamentos"
                i = int(m["chave"][2:])
                if tabela == "lancamentos_cartao":
                    cur.execute("""UPDATE lancamentos_cartao lc SET categoria_id = %s, destino_empresa_id = %s FROM faturas f JOIN cartoes c ON c.id = f.cartao_id
                                   WHERE lc.id = %s AND lc.fatura_id = f.id AND c.organizacao_id = %s""", (m["cat"], m["dest"], i, org))
                else:
                    cur.execute("UPDATE lancamentos SET categoria_id = %s, destino_empresa_id = %s WHERE id = %s AND organizacao_id = %s", (m["cat"], m["dest"], i, org))
                if cur.rowcount != 1:
                    raise ValueError("uma linha não pôde ser atualizada")
            if _imutaveis(cur, e["itens"]) != antes:
                raise ValueError("valor, data ou parcela de alguma linha mudou (isso nunca deveria acontecer)")
            fam, emp = _somas(cur, org, e["itens"])
            if abs(fam - e["fam_depois"]) > 0.005 or abs(emp - e["emp_depois"]) > 0.005:
                raise ValueError("a conferência Família × empresa depois de gravar não bateu com a prévia")
        conn.commit()
    except Exception as ex:
        conn.rollback()
        return False, f"Nada foi gravado: {ex}."
    return True, ""


def _somas(cur, org, chaves):
    """(família, empresa) das despesas dos itens, lidos de dentro da transação."""
    fam = emp = 0.0
    cs = [int(k[2:]) for k in chaves if k.startswith("c:")]
    ls = [int(k[2:]) for k in chaves if k.startswith("l:")]
    for sql, ids in ((_sql_cartao(" AND lc.id = ANY(%(ids)s)"), cs), (_sql_extrato(" AND l.id = ANY(%(ids)s)"), ls)):
        if ids:
            cur.execute(sql, {"org": org, "ids": ids})
            for r in cur.fetchall():
                if r["tipo"] == "receita":
                    continue
                if r["destino_id"] is None: fam += float(r["valor_liq"])
                else: emp += float(r["valor_liq"])
    return round(fam, 2), round(emp, 2)


def divisao_fatura(org, mes, cartao_id=None):
    """Da fatura do mês: Família + empresa(s) a reembolsar = total (soma das linhas, créditos abatendo)."""
    r = db.query_one(
        """SELECT COALESCE(SUM(CASE WHEN lc.destino_empresa_id IS NULL THEN CASE WHEN lc.sinal = 'D' THEN lc.valor ELSE -lc.valor END END), 0) AS familia,
                  COALESCE(SUM(CASE WHEN lc.destino_empresa_id IS NOT NULL THEN CASE WHEN lc.sinal = 'D' THEN lc.valor ELSE -lc.valor END END), 0) AS empresa,
                  COUNT(*) FILTER (WHERE lc.destino_empresa_id IS NOT NULL) AS n_empresa,
                  COALESCE(string_agg(DISTINCT en.nome, ' + '), '') AS nomes
           FROM lancamentos_cartao lc JOIN faturas f ON f.id = lc.fatura_id JOIN cartoes c ON c.id = f.cartao_id LEFT JOIN empresas en ON en.id = lc.destino_empresa_id
           WHERE c.organizacao_id = %s AND f.mes_referencia = %s AND """ + _PASSAGEM + (" AND c.id = %s" if cartao_id else ""),
        (org, mes) + ((cartao_id,) if cartao_id else ()))
    return {"familia": float(r["familia"]), "empresa": float(r["empresa"]), "n_empresa": int(r["n_empresa"]), "nomes": r["nomes"],
            "total": float(r["familia"]) + float(r["empresa"])}


def a_reembolsar_por_mes(org):
    """Recebível da Família: despesas marcadas para empresa e pagas por quem não é a empresa, por mês (cartão + Extrato)."""
    itens = db.acerto_itens(org)
    por_mes = {}
    for it in itens:
        if it["pagador"] is None and it["destino"] is not None:
            por_mes[it["mes"]] = round(por_mes.get(it["mes"], 0.0) + float(it["valor"]), 2)
    return por_mes

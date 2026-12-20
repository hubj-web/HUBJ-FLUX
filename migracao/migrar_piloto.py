# -*- coding: utf-8 -*-
"""Migração conferida do piloto: copia UM conjunto de organizações do banco de origem (dev) para o banco de destino (produção).

Princípios (nada disso é opcional):
  * a ORIGEM só é lida, numa transação READ ONLY e REPEATABLE READ (uma "foto" consistente). Nunca é alterada.
  * o DESTINO precisa estar vazio e ter a MESMA estrutura da origem; senão, nada é feito.
  * tudo é gravado numa única transação e CONFERIDO ali dentro (contagem e hash por tabela, integridade das FKs).
    Qualquer divergência = ROLLBACK, sem ajuste silencioso.
  * os ids são preservados; as sequências são acertadas só depois do commit.
  * as conexões vêm de variáveis de ambiente (nomes em --origem-env / --destino-env). Nenhuma senha é escrita ou impressa.

Modos:  --plano (só lê a origem) | --ensaio (faz tudo no destino e termina em ROLLBACK) | --executar --confirmo MIGRAR-AGORA
"""
import argparse
import datetime
import hashlib
import json
import os
import sys
import time

import psycopg

# Tabelas SEM coluna organizacao_id e como elas chegam até a organização. Toda tabela do banco precisa estar aqui
# ou ter organizacao_id; se aparecer tabela nova sem regra, o script PARA (melhor parar do que esquecer dado).
_O = "organizacao_id = ANY(%(orgs)s)"
REGRAS = {
    "organizacoes": "id = ANY(%(orgs)s)",
    "clientes": "id IN (SELECT cliente_id FROM organizacoes WHERE id = ANY(%(orgs)s) AND cliente_id IS NOT NULL)",
    "usuarios": f"{_O} OR papel = 'super_admin' OR id IN (SELECT usuario_id FROM acessos WHERE {_O})",
    "dividas_parcelas": f"divida_id IN (SELECT id FROM dividas WHERE {_O})",
    "faturas": f"cartao_id IN (SELECT id FROM cartoes WHERE {_O})",
    "holerite_itens": f"holerite_id IN (SELECT id FROM holerites WHERE {_O})",
    "investimentos_movimentos": f"investimento_id IN (SELECT id FROM investimentos WHERE {_O})",
    "lancamentos_anexos": f"lancamento_id IN (SELECT id FROM lancamentos WHERE {_O})",
    "lancamentos_cartao": f"fatura_id IN (SELECT f.id FROM faturas f JOIN cartoes c ON c.id = f.cartao_id WHERE c.{_O})",
    "metas_movimentos": f"meta_id IN (SELECT id FROM metas WHERE {_O})",
    "pessoas_fotos": f"pessoa_id IN (SELECT id FROM pessoas WHERE {_O})",
    "subcategorias": f"categoria_id IN (SELECT id FROM categorias WHERE {_O})",
    "titulos_avisos": f"titulo_id IN (SELECT id FROM titulos WHERE {_O})",
    "transferencias": "org_origem_id = ANY(%(orgs)s) OR org_destino_id = ANY(%(orgs)s)",
}
_USU = REGRAS["usuarios"]
for _t in ("mentor_preferencias", "mentor_uso", "mentor_vistos", "notificacoes_config"):
    REGRAS[_t] = f"usuario_id IN (SELECT id FROM usuarios WHERE {_USU})"


class Abortar(Exception):
    pass


def _conn(nome_env, **kw):
    url = os.environ.get(nome_env)
    if not url:
        raise Abortar(f"A variável {nome_env} não está definida neste CMD.")
    try:
        c = psycopg.connect(url, options="-c timezone=UTC", **kw)
    except Exception as e:  # a mensagem do driver pode conter o host, nunca a senha
        raise Abortar(f"Não consegui conectar usando {nome_env}: {type(e).__name__}")
    return c


def _tabelas(c):
    return [r[0] for r in c.execute("SELECT table_name FROM information_schema.tables WHERE table_schema = 'public' AND table_type = 'BASE TABLE' ORDER BY 1")]


def _colunas(c, t):
    return [r[0] for r in c.execute("SELECT column_name FROM information_schema.columns WHERE table_schema = 'public' AND table_name = %s ORDER BY ordinal_position", (t,))]


def _predicados(c):
    com_org = {r[0] for r in c.execute("SELECT table_name FROM information_schema.columns WHERE table_schema = 'public' AND column_name = 'organizacao_id'")}
    pred, sem = {}, []
    for t in _tabelas(c):
        if t in REGRAS:
            pred[t] = REGRAS[t]
        elif t in com_org:
            pred[t] = _O
        else:
            sem.append(t)
    if sem:
        raise Abortar("Tabela(s) sem regra de migração: " + ", ".join(sem) + ". Nada foi feito. (Avise o desenvolvedor.)")
    return pred


def _estrutura_hash(c):
    return c.execute("""SELECT md5(string_agg(table_name||'.'||column_name||':'||data_type||':'||coalesce(character_maximum_length::text,'')||':'||coalesce(numeric_precision::text,'')||':'||coalesce(numeric_scale::text,'')||':'||is_nullable||':'||coalesce(column_default,''), ',' ORDER BY table_name, column_name))
                        FROM information_schema.columns WHERE table_schema = 'public'""").fetchone()[0]


def _resumo_tabela(c, t, cols, pred, orgs):
    ordenadas = sorted(cols)
    linha = "row(" + ", ".join(f'"{x}"' for x in ordenadas) + ")::text"
    nums = [r[0] for r in c.execute("SELECT column_name FROM information_schema.columns WHERE table_schema='public' AND table_name=%s AND data_type='numeric' ORDER BY 1", (t,))]
    somas = "".join(f', COALESCE(SUM("{n}"), 0)::text' for n in nums)
    sql = f'SELECT count(*), COALESCE(md5(string_agg(md5({linha}), \'\' ORDER BY md5({linha}))), \'\'){somas} FROM "{t}" WHERE {pred}'
    r = c.execute(sql, {"orgs": orgs} if "%(orgs)s" in pred else None).fetchone()
    return {"linhas": r[0], "hash": r[1], "somas": dict(zip(nums, r[2:]))}


def _fks(c):
    """FKs de uma coluna só (todas as do HUB-J FLUX). Se aparecer FK composta, para: melhor parar do que não conferir."""
    out = []
    for r in c.execute("""SELECT conrelid::regclass::text, confrelid::regclass::text, conkey, confkey, conrelid, confrelid, conname FROM pg_constraint WHERE contype = 'f' AND connamespace = 'public'::regnamespace ORDER BY 1, 7"""):
        if len(r[2]) != 1:
            raise Abortar(f"FK composta {r[6]} não suportada pelo conferidor.")
        col = c.execute("SELECT attname FROM pg_attribute WHERE attrelid = %s AND attnum = %s", (r[4], r[2][0])).fetchone()[0]
        rcol = c.execute("SELECT attname FROM pg_attribute WHERE attrelid = %s AND attnum = %s", (r[5], r[3][0])).fetchone()[0]
        out.append((r[0].strip('"'), col, r[1].strip('"'), rcol))
    return out


def _fk_fora_do_escopo(src, pred, orgs):
    """Linhas dentro do escopo que apontam para linha fora dele (ex.: transferência para uma organização que não está na lista)."""
    bad = []
    for t, col, p, pc in _fks(src):
        sql = f'SELECT count(*) FROM "{t}" WHERE ({pred[t]}) AND "{col}" IS NOT NULL AND "{col}" NOT IN (SELECT "{pc}" FROM "{p}" WHERE {pred[p]})'
        n = src.execute(sql, {"orgs": orgs}).fetchone()[0]
        if n:
            bad.append((t, col, p, n))
    return bad


def _fk_orfas(dst):
    bad = []
    for t, col, p, pc in _fks(dst):
        n = dst.execute(f'SELECT count(*) FROM "{t}" c WHERE c."{col}" IS NOT NULL AND NOT EXISTS (SELECT 1 FROM "{p}" x WHERE x."{pc}" = c."{col}")').fetchone()[0]
        if n:
            bad.append((t, col, p, n))
    return bad


def _ordem(tabelas, fks):
    # só para a ordem de leitura/cópia ficar previsível (pais antes dos filhos quando dá); a integridade vem da conferência de FKs
    dep = {t: set() for t in tabelas}
    for t, _c, p, _pc in fks:
        if t != p:
            dep[t].add(p)
    ordem, feitas = [], set()
    while len(ordem) < len(tabelas):
        prontos = [t for t in tabelas if t not in feitas and dep[t] <= feitas]
        if not prontos:
            prontos = [t for t in tabelas if t not in feitas][:1]   # ciclo (ex.: lancamentos x transferencias)
        for t in prontos:
            ordem.append(t)
            feitas.add(t)
    return ordem


def executar(args):
    orgs = [int(x) for x in args.orgs.split(",") if x.strip()]
    if not orgs:
        raise Abortar("Informe --orgs com os ids das organizações (ex.: --orgs 1,2).")
    modo = "plano" if args.plano else ("executar" if args.executar else "ensaio")
    if modo == "executar" and args.confirmo != "MIGRAR-AGORA":
        raise Abortar("Para gravar de verdade, repita o comando com:  --confirmo MIGRAR-AGORA")
    inicio = time.time()
    src = _conn(args.origem_env)
    src.read_only = True
    src.isolation_level = psycopg.IsolationLevel.REPEATABLE_READ
    relatorio = {"modo": modo, "quando_utc": datetime.datetime.now(datetime.timezone.utc).isoformat(timespec="seconds"), "orgs": orgs}
    try:
        pred = _predicados(src)
        tabelas = list(pred)
        # organizações pedidas existem? e o cliente delas tem outras organizações que ficaram de fora?
        achadas = [r[0] for r in src.execute("SELECT id FROM organizacoes WHERE id = ANY(%s)", (orgs,))]
        if sorted(achadas) != sorted(orgs):
            raise Abortar(f"Organização(ões) não encontrada(s) na origem: {sorted(set(orgs) - set(achadas))}")
        irmas = src.execute("SELECT id, nome FROM organizacoes WHERE cliente_id IN (SELECT cliente_id FROM organizacoes WHERE id = ANY(%s) AND cliente_id IS NOT NULL) AND NOT (id = ANY(%s))", (orgs, orgs)).fetchall()
        if irmas and not args.so_estas:
            raise Abortar("Estas organizações pertencem ao mesmo cliente e ficariam de fora: " + ", ".join(f"{i} ({n})" for i, n in irmas) + ". Inclua-as em --orgs, ou use --so-estas se for de propósito.")
        fora = _fk_fora_do_escopo(src, pred, orgs)
        if fora:
            raise Abortar("Há vínculos que apontam para fora do escopo (nada foi feito): " + "; ".join(f"{t}.{c} -> {p}: {n} linha(s)" for t, c, p, n in fora))
        cols = {t: _colunas(src, t) for t in tabelas}
        origem = {t: _resumo_tabela(src, t, cols[t], pred[t], orgs) for t in tabelas}
        relatorio["origem"] = origem
        relatorio["estrutura_origem"] = _estrutura_hash(src)
        total = sum(v["linhas"] for v in origem.values())
        print(f"Origem lida (somente leitura): {total} linhas em {sum(1 for v in origem.values() if v['linhas'])} tabelas com dados.")
        if modo == "plano":
            _imprimir(origem)
            _gravar_relatorio(args, relatorio)
            print("PLANO OK. Nada foi gravado em lugar nenhum.")
            return 0

        dst = _conn(args.destino_env)
        try:
            super_ = dst.execute("SELECT rolsuper FROM pg_roles WHERE rolname = current_user").fetchone()[0]
            if not super_:
                raise Abortar("O usuário do destino não pode suspender as checagens de FK durante a cópia (precisa ser superusuário do Postgres).")
            if _tabelas(dst) != _tabelas(src) or _estrutura_hash(dst) != relatorio["estrutura_origem"]:
                raise Abortar("A estrutura do destino NÃO é igual à da origem. Nada foi feito.")
            ocupadas = {t: dst.execute(f'SELECT count(*) FROM "{t}"').fetchone()[0] for t in tabelas}
            ocupadas = {t: n for t, n in ocupadas.items() if n}
            if ocupadas:
                raise Abortar("O destino NÃO está vazio (" + ", ".join(f"{t}={n}" for t, n in ocupadas.items()) + "). Nada foi feito.")
            dst.execute("SET LOCAL session_replication_role = replica")
            for t in _ordem(tabelas, _fks(src)):
                if not origem[t]["linhas"]:
                    continue
                c_dst = _colunas(dst, t)
                if sorted(c_dst) != sorted(cols[t]):
                    raise Abortar(f"Colunas de {t} diferem entre origem e destino.")
                lista = ", ".join(f'"{x}"' for x in c_dst)
                p = pred[t]
                saida = f'COPY (SELECT {lista} FROM "{t}" WHERE {p}) TO STDOUT'
                if "%(orgs)s" in p:   # COPY não aceita parâmetros: o predicado leva os ids literais
                    saida = saida.replace("%(orgs)s", "ARRAY[" + ",".join(str(i) for i in orgs) + "]::bigint[]")
                with src.cursor().copy(saida) as co, dst.cursor().copy(f'COPY "{t}" ({lista}) FROM STDIN') as ci:
                    for bloco in co:
                        ci.write(bloco)
            # conferência DENTRO da transação
            diverg, destino = [], {}
            for t in tabelas:
                d = _resumo_tabela(dst, t, _colunas(dst, t), "true", orgs)
                destino[t] = d
                if d != origem[t]:
                    diverg.append((t, origem[t]["linhas"], d["linhas"]))
            relatorio["destino"] = destino
            if diverg:
                raise Abortar("DIVERGÊNCIA origem × destino (tudo desfeito): " + "; ".join(f"{t}: origem {a} x destino {b}" for t, a, b in diverg))
            orfas = _fk_orfas(dst)
            if orfas:
                raise Abortar("FKs órfãs no destino (tudo desfeito): " + "; ".join(f"{t}.{c}->{p}: {n}" for t, c, p, n in orfas))
            print(f"Conferência dentro da transação: {len(tabelas)} tabelas, contagem, hash e somas iguais; 0 FKs órfãs.")
            if modo == "ensaio":
                dst.rollback()
                relatorio["resultado"] = "ENSAIO OK (rollback: nada ficou gravado)"
                _imprimir(origem)
                _gravar_relatorio(args, relatorio)
                print("ENSAIO OK. Tudo foi conferido e DESFEITO (rollback). Nada ficou gravado no destino.")
                return 0
            dst.commit()
            # sequências: só depois do commit (idempotente: pode rodar de novo)
            n_seq = 0
            for t in tabelas:
                for (col,) in dst.execute("SELECT column_name FROM information_schema.columns WHERE table_schema='public' AND table_name=%s AND column_default LIKE 'nextval%%'", (t,)).fetchall():
                    seq = dst.execute("SELECT pg_get_serial_sequence(%s, %s)", (f'"{t}"', col)).fetchone()[0]
                    if seq:
                        dst.execute("SELECT setval(%s, GREATEST((SELECT COALESCE(MAX(\"" + col + "\"), 1) FROM \"" + t + "\"), 1), (SELECT MAX(\"" + col + "\") IS NOT NULL FROM \"" + t + "\"))", (seq,))
                        n_seq += 1
            dst.commit()
            final = {t: _resumo_tabela(dst, t, _colunas(dst, t), "true", orgs) for t in tabelas}
            if final != origem:
                raise Abortar("ATENÇÃO: depois do commit a conferência final divergiu. NÃO libere o uso; restaure o backup pré-migração.")
            relatorio["resultado"] = f"MIGRADO E CONFERIDO ({n_seq} sequências acertadas)"
            relatorio["duracao_s"] = round(time.time() - inicio, 1)
            _imprimir(origem)
            _gravar_relatorio(args, relatorio)
            print("MIGRAÇÃO CONCLUÍDA E CONFERIDA. A origem não foi alterada.")
            return 0
        except BaseException:
            try:
                dst.rollback()
            except Exception:
                pass
            raise
        finally:
            dst.close()
    finally:
        try:
            src.rollback()
        finally:
            src.close()


def _imprimir(origem):
    print(f"{'tabela':38}{'linhas':>8}   somas numéricas")
    for t, v in origem.items():
        if v["linhas"]:
            s = ", ".join(f"{k}={x}" for k, x in v["somas"].items())
            print(f"{t:38}{v['linhas']:>8}   {s}")


def _gravar_relatorio(args, rel):
    if args.relatorio:
        with open(args.relatorio, "w", encoding="utf-8") as f:
            json.dump(rel, f, ensure_ascii=False, indent=1, default=str)
        print(f"Relatório gravado em {args.relatorio} (só contagens, hashes e somas; nenhuma linha de dado).")


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--orgs", required=True, help="ids das organizações, separados por vírgula (ex.: 1,2)")
    ap.add_argument("--origem-env", default="ORIGEM_URL")
    ap.add_argument("--destino-env", default="DESTINO_URL")
    g = ap.add_mutually_exclusive_group(required=True)
    g.add_argument("--plano", action="store_true")
    g.add_argument("--ensaio", action="store_true")
    g.add_argument("--executar", action="store_true")
    ap.add_argument("--confirmo", default="")
    ap.add_argument("--so-estas", action="store_true", help="aceita deixar de fora outras organizações do mesmo cliente")
    ap.add_argument("--relatorio", default="")
    a = ap.parse_args(argv)
    try:
        return executar(a)
    except Abortar as e:
        print(f"\n⛔ PARADO: {e}")
        return 2


if __name__ == "__main__":
    sys.exit(main())

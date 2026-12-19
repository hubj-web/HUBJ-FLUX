# -*- coding: utf-8 -*-
"""Importação de extrato bancário (CSV e OFX): leitura, mapeamento de colunas, classificação e regras de duplicidade e transferência.
Módulo puro: não grava nada nem acessa o banco."""
import csv
import io
import re
import unicodedata
from datetime import date, datetime, timedelta

CAMPOS = ["data", "descricao", "valor", "tipo", "conta", "categoria", "forma", "observacao", "conta_destino", "cartao"]
ROTULOS = {"data": "Data", "descricao": "Descrição", "valor": "Valor (com sinal)", "tipo": "Tipo (receita/despesa/transferência)", "conta": "Conta",
           "categoria": "Categoria", "forma": "Forma de pagamento", "observacao": "Observação", "conta_destino": "Conta de destino (transferência)", "cartao": "Cartão (compra no cartão)",
           "credito": "Crédito (coluna só de entradas)", "debito": "Débito (coluna só de saídas)"}
SINONIMOS = {
    "data": ["data", "date", "dt", "data lancamento", "data movimento", "dtposted", "data da transacao"],
    "descricao": ["descricao", "descri", "historico", "memo", "name", "lancamento", "detalhe", "estabelecimento", "titulo"],
    "valor": ["valor", "amount", "trnamt", "value", "montante", "valor r"],
    "tipo": ["tipo", "type", "natureza", "movimento", "operacao"],
    "conta": ["conta", "account", "banco", "conta origem"],
    "categoria": ["categoria", "category"],
    "forma": ["forma", "forma de pagamento", "forma pagamento", "pagamento", "meio"],
    "observacao": ["observacao", "obs", "observ", "nota", "notas"],
    "conta_destino": ["conta destino", "destino", "conta de destino", "para"],
    "cartao": ["cartao", "cartao de credito", "card"],
    "credito": ["credito", "entrada", "entradas", "credit"],
    "debito": ["debito", "saida", "saidas", "debit"],
}
MODELO_CSV = ("data;descricao;valor;tipo;conta;categoria;forma_pagamento;observacao;conta_destino;cartao\n"
              "01/12/2026;Salário empresa;12000,00;receita;Banco;Salário;Depósito em conta;;;\n"
              "02/12/2026;Aluguel;-2500,00;despesa;Banco;Moradia;Pix;Pago no dia;;\n"
              "03/12/2026;Transferência para a Reserva;-1500,00;transferencia;Banco;;Pix;;Reserva;\n"
              "05/12/2026;Mercado Boa Compra;-180,50;despesa;;Mercado;Cartão de Crédito;;;Caixa Elo\n"
              "28/12/2026;Pagamento fatura cartão;-400,00;pagamento_fatura;Banco;;Pix;;;Caixa Elo\n")


def norm(s):
    s = unicodedata.normalize("NFKD", str(s or "").lower())
    s = "".join(c for c in s if not unicodedata.combining(c))
    return re.sub(r"\s+", " ", re.sub(r"[^a-z0-9 ]", " ", s)).strip()


def norm_desc(s):
    """Descrição normalizada para comparar: sem acento, sem números soltos de data/hora, sem espaços sobrando."""
    t = norm(s)
    t = re.sub(r"\b\d{1,2} \d{1,2}( \d{2,4})?\b", " ", t)
    return re.sub(r"\s+", " ", t).strip()


# ---------- valores e datas ----------

def parse_valor(s):
    """'1.234,56', '-1234.56', '(123,45)', 'R$ 10,00', '10,00-' → float com sinal. None se não for número."""
    if s is None:
        return None
    t = str(s).strip().replace("R$", "").replace(" ", "").replace("\u00a0", "")
    if not t:
        return None
    neg = t.startswith("-") or t.endswith("-") or (t.startswith("(") and t.endswith(")"))
    t = t.strip("-()+")
    if "," not in t and t.count(".") == 1 and len(t.rsplit(".", 1)[1]) == 3 and t.rsplit(".", 1)[0].isdigit():
        t = t.replace(".", "")  # 1.234 = mil duzentos e trinta e quatro (padrão brasileiro)
    elif "," in t and "." in t:
        t = t.replace(".", "").replace(",", ".") if t.rfind(",") > t.rfind(".") else t.replace(",", "")
    elif "," in t:
        t = t.replace(",", ".")
    elif t.count(".") > 1:
        t = t.replace(".", "")
    try:
        v = float(t)
    except ValueError:
        return None
    return -v if neg else v


def parse_valor_ofx(s):
    """No OFX o separador decimal é ponto (ou vírgula em alguns bancos); sem milhar."""
    try:
        return float(str(s).strip().replace(",", "."))
    except ValueError:
        return None


def parse_data(s):
    t = str(s or "").strip()
    if re.match(r"^\d{8}", t) and "/" not in t and "-" not in t:
        t = t[:8]
    t = t[:19]
    for fmt in ("%d/%m/%Y", "%Y-%m-%d", "%d/%m/%y", "%d-%m-%Y", "%Y%m%d", "%d.%m.%Y", "%d/%m/%Y %H:%M:%S", "%Y-%m-%d %H:%M:%S"):
        try:
            return datetime.strptime(t if " " in fmt else t.split(" ")[0], fmt).date()
        except ValueError:
            continue
    return None


# ---------- CSV ----------

def _decodificar(b):
    for enc in ("utf-8-sig", "cp1252", "latin-1"):
        try:
            return b.decode(enc)
        except UnicodeDecodeError:
            continue
    return b.decode("utf-8", "replace")


def ler_csv(conteudo):
    """Devolve {'colunas': [...], 'linhas': [[...]]}. Acha o delimitador e a linha de cabeçalho (pula linhas de título do banco)."""
    texto = _decodificar(conteudo)
    amostra = "\n".join(texto.splitlines()[:20])
    delim = max([";", ",", "\t", "|"], key=lambda d: amostra.count(d))
    regs = [r for r in csv.reader(io.StringIO(texto), delimiter=delim) if any((c or "").strip() for c in r)]
    if not regs:
        return {"colunas": [], "linhas": []}
    ini = 0
    for i, r in enumerate(regs[:15]):
        if len([c for c in r if c.strip()]) >= 2 and any(norm(c) in sum(SINONIMOS.values(), []) or any(norm(c).startswith(s) for s in ("data", "valor", "descri", "histor")) for c in r):
            ini = i
            break
    cab = [c.strip() for c in regs[ini]]
    linhas = [r + [""] * (len(cab) - len(r)) for r in regs[ini + 1:]]
    return {"colunas": cab, "linhas": linhas}


def sugerir_mapeamento(colunas):
    mapa, usados = {}, set()
    normas = [norm(c) for c in colunas]
    for campo in CAMPOS + ["credito", "debito"]:
        for sin in SINONIMOS[campo]:
            for i, n in enumerate(normas):
                if i not in usados and (n == sin or (len(sin) >= 4 and n.startswith(sin))):
                    mapa[campo] = i
                    usados.add(i)
                    break
            if campo in mapa:
                break
    return mapa


def linhas_do_csv(dados, mapa):
    """Converte as linhas do CSV (já lidas) em linhas padronizadas usando o mapeamento {campo: índice}."""
    def cel(r, campo):
        i = mapa.get(campo)
        return (r[i].strip() if i is not None and i < len(r) else "")
    out = []
    for n, r in enumerate(dados["linhas"], start=1):
        dt = parse_data(cel(r, "data"))
        valor = parse_valor(cel(r, "valor"))
        if valor is None and ("credito" in mapa or "debito" in mapa):
            cr, de = parse_valor(cel(r, "credito")), parse_valor(cel(r, "debito"))
            if cr:
                valor = abs(cr)
            elif de:
                valor = -abs(de)
        out.append({"n": n, "data": dt, "descricao": cel(r, "descricao"), "valor_bruto": valor, "tipo_arq": norm(cel(r, "tipo")), "conta_nome": cel(r, "conta"),
                    "categoria_nome": cel(r, "categoria"), "forma_nome": cel(r, "forma"), "obs": cel(r, "observacao"), "destino_nome": cel(r, "conta_destino"),
                    "cartao_nome": cel(r, "cartao"), "erro": None if (dt and valor is not None and cel(r, "descricao")) else "linha incompleta (data, descrição ou valor ausente/inválido)"})
    return out


# ---------- OFX ----------

def ler_ofx(conteudo):
    texto = _decodificar(conteudo)
    def tag(bloco, nome):
        m = re.search(rf"<{nome}>\s*([^<\r\n]*)", bloco, re.I)
        return m.group(1).strip() if m else ""
    linhas = []
    for i, blk in enumerate(re.findall(r"<STMTTRN>(.*?)(?=</STMTTRN>|<STMTTRN>|</BANKTRANLIST>)", texto, re.S | re.I), start=1):
        dt = parse_data(tag(blk, "DTPOSTED")[:8])
        valor = parse_valor_ofx(tag(blk, "TRNAMT"))
        nome, memo = tag(blk, "NAME"), tag(blk, "MEMO")
        desc = memo if memo and (not nome or norm(nome) in norm(memo)) else (f"{nome} {memo}".strip() if nome and memo else (nome or memo))
        linhas.append({"n": i, "data": dt, "descricao": desc, "valor_bruto": valor, "tipo_arq": "", "conta_nome": "", "categoria_nome": "",
                       "forma_nome": "", "obs": "", "destino_nome": "", "cartao_nome": "", "fitid": tag(blk, "FITID"),
                       "erro": None if (dt and valor is not None) else "lançamento sem data ou valor"})
    saldo = None
    m = re.search(r"<LEDGERBAL>(.*?)(?:</LEDGERBAL>|<AVAILBAL>|</STMTRS>)", texto, re.S | re.I)
    if m:
        v, d = parse_valor_ofx(tag(m.group(1), "BALAMT")), parse_data(tag(m.group(1), "DTASOF")[:8])
        if v is not None:
            saldo = {"valor": v, "data": d}
    return {"linhas": linhas, "saldo": saldo, "conta_ofx": tag(texto, "ACCTID"), "banco_ofx": tag(texto, "BANKID") or tag(texto, "ORG")}


# ---------- classificação ----------

RE_FATURA = re.compile(r"\b(pag(?:to|amento|\.)?\s*(?:de\s*)?(?:da\s*)?fat(?:ura)?|fatura\s*(?:do\s*)?cart|pgto\s*cart|pag\s*fat|pagto?\s*cartao|debito\s*fatura)", re.I)
RE_TRANSF = re.compile(r"\b(transf(?:erencia)?\.?\s*(?:entre\s*)?(?:contas?|propria|mesma titularidade|p/?\s*conta)|ted\s*mesma|resgate|aplicacao|aplic\s|investimento|reserva)", re.I)


def eh_pagamento_fatura(desc):
    return bool(RE_FATURA.search(norm(desc)))


def dica_transferencia(desc):
    return bool(RE_TRANSF.search(norm(desc)))


RE_TRANSF_GENERICA = re.compile(r"\b(transf(?:erencia)?\.?\s*(?:pix\s*)?(?:recebida|enviada|realizada|efetuada|de\s|para\s)|ted\s*(?:recebida|enviada)|doc\s*(?:recebido|enviado))", re.I)
RE_CONTA_PROPRIA = re.compile(r"\b(conta\s*salario|mesma\s*titularidade|conta\s*propria|propria\s*conta|outra\s*conta)", re.I)


def dica_conta_propria(desc, nomes):
    """Linha que PARECE transferência vinda/indo para conta do próprio usuário ou da família: 'Transferência recebida — Diego B Carvalho (conta salário)'.
    Exige palavra de transferência E (menção a conta própria OU o nome de alguém do espaço). Cliente que pagou por transferência não entra aqui."""
    d = norm(desc)
    if not RE_TRANSF_GENERICA.search(d):
        return False
    if RE_CONTA_PROPRIA.search(d):
        return True
    toks = {w for n in nomes for w in norm(n).split() if len(w) >= 4}
    return any(w in d.split() for w in toks)


def tipo_inicial(linha):
    """'receita'|'despesa'|'transferencia'|'pagamento_fatura'|'compra_cartao'. Sinal do valor ou coluna de tipo do arquivo."""
    t = linha.get("tipo_arq") or ""
    v = linha.get("valor_bruto") or 0
    if "fatura" in t:
        return "pagamento_fatura"
    if t.startswith("transf"):
        return "transferencia"
    if linha.get("cartao_nome") and "pagamento" not in t:
        return "compra_cartao"
    if t.startswith(("rec", "entrada", "credit", "cred")) and not t.startswith("desp"):
        return "receita"
    if t.startswith(("desp", "saida", "debit", "deb")):
        return "despesa"
    if eh_pagamento_fatura(linha.get("descricao")) and v < 0:
        return "pagamento_fatura"
    return "receita" if v > 0 else "despesa"


def casar_transferencias(linhas, tolerancia_dias=3):
    """Liga as duas pontas de uma transferência entre contas próprias: valores opostos e iguais, contas diferentes, datas próximas,
    e pelo menos um dos lados com pista de transferência (tipo no arquivo ou descrição). Cada linha só entra em um par.
    linhas: [{idx, conta_id, data, valor(signed), tipo, descricao}]. Devolve [(idx_saida, idx_entrada)]."""
    pares, usadas = [], set()
    cand = [l for l in linhas if l.get("conta_id") and l.get("tipo") in ("receita", "despesa", "transferencia")]
    for a in sorted([l for l in cand if l["valor"] < 0], key=lambda x: (x["data"], x["idx"])):
        if a["idx"] in usadas:
            continue
        melhor = None
        for b in cand:
            if b["idx"] in usadas or b["valor"] <= 0 or b["conta_id"] == a["conta_id"] or round(abs(a["valor"]), 2) != round(b["valor"], 2):
                continue
            dist = abs((a["data"] - b["data"]).days)
            if dist > tolerancia_dias:
                continue
            pista = a["tipo"] == "transferencia" or b["tipo"] == "transferencia" or dica_transferencia(a["descricao"]) or dica_transferencia(b["descricao"])
            if not pista:
                continue
            if melhor is None or dist < melhor[0]:
                melhor = (dist, b)
        if melhor:
            pares.append((a["idx"], melhor[1]["idx"]))
            usadas.update((a["idx"], melhor[1]["idx"]))
    return pares


def chave_duplicidade(conta_id, data, valor, descricao):
    return (conta_id, data, round(abs(float(valor)), 2), norm_desc(descricao))


def marcar_duplicadas(chaves_linhas, existentes):
    """chaves_linhas: [(idx, chave)] na ordem do arquivo; existentes: {chave: quantidade já no sistema}.
    A mesma chave pode se repetir no arquivo (dois cafés iguais no mesmo dia): só as primeiras `quantidade` são duplicadas."""
    restante, dup = dict(existentes), set()
    for idx, ch in chaves_linhas:
        if restante.get(ch, 0) > 0:
            restante[ch] -= 1
            dup.add(idx)
    return dup

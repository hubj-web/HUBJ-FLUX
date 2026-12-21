# -*- coding: utf-8 -*-
"""Rotina diária (agendador da Railway): chama o app, uma vez por dia, para
  1) apagar os espaços cujo prazo de arrependimento (15 dias) venceu, e limpar o histórico de acesso com mais de 12 meses;
  2) disparar os lembretes de vencimento e os avisos de contas.
Sem dependências: só biblioteca padrão. Não importa nada do app. Nunca imprime o segredo.
Variáveis: APP_BASE_URL (https://flux.hubj.com.br) e CRON_SECRET (as mesmas do app).
Sai com 0 se tudo deu certo; 1 se alguma chamada falhou (o agendador da Railway marca a execução como falha); 2 se faltou configuração."""
import json
import os
import sys
import time
import urllib.error
import urllib.parse
import urllib.request

ROTAS = ("/exclusao/tarefa", "/tarefas/lembretes")  # a exclusão e a retenção não dependem dos lembretes funcionarem


def chamar(base, rota, token, tentativas, espera, timeout):
    url = base.rstrip("/") + rota + "?" + urllib.parse.urlencode({"token": token})
    motivo = "?"
    for i in range(1, tentativas + 1):
        try:
            with urllib.request.urlopen(urllib.request.Request(url, headers={"User-Agent": "hubj-rotina-diaria"}), timeout=timeout) as r:
                dados = json.loads(r.read().decode("utf-8") or "{}")
            if dados.get("ok") is not True:
                motivo = "resposta sem ok"
            elif dados.get("falhas"):
                return False, f"{dados.get('falhas')} exclusão(ões) falharam ({dados.get('executadas', 0)} executadas)"
            else:
                resumo = ", ".join(f"{k}={v}" for k, v in sorted(dados.items()) if k != "ok" and isinstance(v, int))
                return True, resumo or "ok"
        except urllib.error.HTTPError as e:
            motivo = f"HTTP {e.code}"
            if e.code in (401, 403, 404):  # segredo errado ou rota ausente: repetir não adianta
                return False, motivo
        except Exception as e:  # sem rede, tempo esgotado, resposta que não é JSON...
            motivo = type(e).__name__
        if i < tentativas:
            time.sleep(espera)
    return False, motivo


def main():
    base = os.environ.get("APP_BASE_URL", "").strip()
    token = os.environ.get("CRON_SECRET", "").strip()
    if not base or not token:
        print("rotina_diaria: faltam APP_BASE_URL e/ou CRON_SECRET")
        return 2
    tentativas = int(os.environ.get("ROTINA_TENTATIVAS", "3"))
    espera = float(os.environ.get("ROTINA_ESPERA", "20"))
    timeout = float(os.environ.get("ROTINA_TIMEOUT", "120"))
    ok_geral = True
    for rota in ROTAS:
        ok, info = chamar(base, rota, token, tentativas, espera, timeout)
        print(f"rotina_diaria {rota}: {'OK' if ok else 'FALHOU'} ({info})", flush=True)
        ok_geral = ok_geral and ok
    return 0 if ok_geral else 1


if __name__ == "__main__":
    sys.exit(main())

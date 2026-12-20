# Migração conferida do piloto (dev → produção)

Regras: a origem (dev) só é LIDA. O destino precisa estar vazio e com a mesma estrutura. Tudo é gravado numa transação
e conferido ali dentro; divergência = ROLLBACK. Senhas ficam só em variáveis do CMD (nunca no chat, nunca em arquivo).

## Preparação (uma vez, no CMD, na pasta do projeto)
    pip install "psycopg[binary]"
    pip install -r requirements.txt

## Conexões (CMD; trocar pelos valores do Railway, com o TCP Proxy ligado só durante a janela)
    set ORIGEM_URL=<string de conexão do Postgres do DEV>
    set DESTINO_URL=<string de conexão do Postgres da PRODUÇÃO>

## Etapa 4 (sem gravar nada)
1. Plano (só lê o dev):
       python migracao\migrar_piloto.py --orgs <ids> --plano --relatorio plano.json
2. Números da origem (só lê o dev):
       set DATABASE_URL_CONFERIR=%ORIGEM_URL%
       python migracao\conferir_piloto.py --orgs <ids> --saida origem.json
3. Ensaio (faz tudo na produção e DESFAZ; nada fica gravado):
       python migracao\migrar_piloto.py --orgs <ids> --ensaio --relatorio ensaio.json

## Etapa 5 (virada, só com aprovado explícito)
    (dev em manutenção + backups manuais "pre-migracao" do dev e da produção)
    python migracao\migrar_piloto.py --orgs <ids> --executar --confirmo MIGRAR-AGORA --relatorio migracao.json
    set DATABASE_URL_CONFERIR=%DESTINO_URL%
    python migracao\conferir_piloto.py --orgs <ids> --saida destino.json
    python migracao\conferir_piloto.py --comparar origem.json destino.json

## Como desfazer
- Antes do commit: nada a fazer (ROLLBACK automático).
- Depois do commit e antes da família usar: restaurar o backup "pre-migracao" da produção em serviço novo e apontar o app para ele (ou
  recriar a produção vazia). O dev nunca foi alterado.

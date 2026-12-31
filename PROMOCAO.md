# Promoção dev → produção (HUB-J FLUX)

## Regras
- Cliente nunca entra em desenvolvimento. Dev = só dados fictícios (faixa vermelha fixa em todas as telas).
- Produção e dev NÃO compartilham banco, SESSION_SECRET_KEY, credenciais Google, RESEND_API_KEY nem qualquer variável.
- Toda promoção sai de um commit já aprovado no dev. A versão (7 primeiros caracteres do commit) aparece no rodapé e em `/saude`.

## Variáveis da produção (todas exclusivas dela)
| Variável | Valor |
|---|---|
| AMBIENTE | `producao` (sem isso o app mostra a faixa de teste) |
| DATABASE_URL | banco Postgres PRÓPRIO da produção |
| SESSION_SECRET_KEY | nova, aleatória, 32+ caracteres (o app recusa subir se for fraca) |
| APP_BASE_URL | `https://<subdomínio>` (o app recusa subir sem https) |
| SUPER_ADMIN_EMAIL | e-mail do Super Admin |
| GOOGLE_CLIENT_ID / SECRET | credencial própria; redirect URI da produção cadastrada no Google |
| RESEND_API_KEY / EMAIL_REMETENTE | próprios |
| CRON_SECRET | novo |
| ANTHROPIC_API_KEY | NÃO definir até rotacionar os segredos |
| MANUTENCAO | `1` liga a página de manutenção (503); remover desliga |

## Promover uma versão
1. No dev: suíte de testes verde, commit aprovado.
2. Anotar o commit (`git log -1 --format=%h`).
3. Se houver SQL de migração: backup da produção, rodar o SQL ANTES do código.
4. Fazer o deploy desse commit na produção.
5. Conferir `https://<subdomínio>/saude`: `status ok`, `ambiente producao`, `versao` = commit anotado.
6. Registrar data, commit e resultado abaixo.

## Desfazer
- Código: redeploy do commit anterior (`versao` em /saude confirma).
- Dados: restaurar o backup (procedimento testado registrado no relatório de restauração).

## Registro de promoções
| Data | Commit | Quem | Resultado |
|---|---|---|---|
| | | | |

## Suporte
- Pedir ao usuário o **código do erro** exibido na página de erro e a **versão** do rodapé. O log traz código, rota, usuário e organização, nunca valores.
- Super Admin não acessa finanças das organizações (testado). Nenhum acesso de suporte é silencioso.

## Privacidade: ordem obrigatória (passo 2)
O código de auditoria grava na tabela `auditoria`. Antes de promover este commit:
1. Aplicar `privacidade_estrutura_em_blocos.sql` (8 blocos) no dev e depois na produção, e conferir com `privacidade_verificar.sql`.
2. Só então publicar o código. Se o SQL ainda não estiver aplicado, o app continua funcionando (a auditoria só registra aviso `auditoria_nao_gravada` no log), mas o histórico não é gravado.
3. Logs: a mensagem de exceção e a query string da URL são omitidas por padrão (`logs_seguros.py`). Para diagnosticar, use o código do erro (`erro_id`) e o traceback, que continuam no log.

## Privacidade: passo 3 (exportação, "Meus dados")
- Não há SQL novo neste passo (usa a tabela `auditoria` do passo 1). O tipo `exportacao` entra na lista de tipos aceitos.
- Rota nova: `/meus-dados/` (só administrador da organização; Super Admin e membros recebem 403) e `POST /meus-dados/exportar`.
- Conferir no dev com dado FICTÍCIO antes de promover (roteiro no relatório do passo 3). Na produção, só depois de aprovado.
- Todo arquivo novo do app é coberto por `teste_exportacao.py`: tabela ou coluna nova no banco sem decisão de exportação quebra a suíte.

## Privacidade: passo 4 (convites com validade e uso único)
- Sem SQL novo: usa a tabela `convites` que já existe no dev e na produção (estava sem uso).
- Convite novo vale 7 dias e só uma vez; guarda só o hash do código; o link `/login/convite/<código>` não dá acesso sozinho (entra quem faz login com o Google usando o e-mail convidado, verificado).
- Membro convidado começa no perfil Essencial (padrão da tabela `acessos`). Quem foi convidado ANTES desta versão (sem registro de convite) continua entrando.
- Login com Google agora exige `email_verified = true` (antes, a ausência da informação era aceita).
- Convidar a Natália na produção (depois de promovido): Configurações > Usuários > Convidar usuário > e-mail Google dela > Membro. Se o e-mail automático não estiver configurado, o app avisa e ela entra direto pelo login do Google com esse e-mail, dentro de 7 dias.

## Privacidade: passo 5 (excluir o espaço, com 15 dias de arrependimento)
- Sem SQL novo: usa a tabela `exclusoes` criada no passo 1 (já aplicada no dev e na produção).
- O administrador pede em Configurações > Meus dados (nome do espaço + e-mail da conta + "estou ciente"). Nada é apagado: durante 15 dias o espaço fica só com o aviso (desistir / baixar os dados) e os lembretes pausam. Todos do espaço recebem e-mail (se o envio estiver configurado).
- A exclusão definitiva roda na rotina diária: `GET /exclusao/tarefa?token=<CRON_SECRET>` (e também dentro de `/tarefas/lembretes`, que já existe). **Conferir na Railway que pelo menos uma dessas duas rotinas está agendada**; sem agendamento, o pedido vence mas não executa.
- Execução: uma transação só (tudo ou nada); apaga filhas antes das mães, confere que nada sobrou e grava em `exclusoes` apenas contagens por tabela. Se falhar, nada é apagado e tenta de novo na próxima rodada (log: `exclusao_falhou ... erro=<tipo>`).
- O Super Admin NÃO exclui mais espaço (a rota antiga só avisa; só suspende). Ver a data prevista na lista de organizações.
- Backups: o que for apagado continua nos backups até eles vencerem (Daily 6d / Weekly 27d / Monthly 89d). Isso entra no texto da política (passo 6).
- Testar SÓ com espaço fictício. Nunca pedir a exclusão do espaço real (Família Silva Carvalho) para testar.

## Privacidade: passo 6 (preparação): fontes hospedadas no app
- Sem SQL. As letras (Baloo 2, Inter, IBM Plex Mono, licença OFL) saem de `static/fonts/` via `static/fontes.css`; `base.html` não chama mais `fonts.googleapis.com`. Teste: `teste_fontes.py` (qualquer chamada a servidor externo de fonte/script quebra a suíte).
- Conferir no dev: abrir o app com o DevTools > Rede e ver que nenhuma requisição vai ao Google além do login.
- A tela de aceite NÃO foi construída; depende da aprovação do texto v0.2.

## Privacidade: pacote "retenção + aceite + fontes" (próximo deploy)
**SQL (1 bloco, rodar ANTES do código, primeiro no dev, depois na produção; backup antes):** `privacidade_retencao_em_blocos.sql`. Conferir com `privacidade_retencao_verificar.sql` (tem_excecao e tem_limite_12_meses = true). Desfazer: `privacidade_retencao_desfazer.sql`. Não altera nenhum dado.
- **Retenção:** a rotina diária (`/tarefas/lembretes` e `/exclusao/tarefa`, com token) apaga histórico de acesso com mais de 12 meses. O banco só aceita essa exclusão com o aviso `hubj.limpeza_auditoria` ligado na transação e só para linhas antigas; `aceites` e `exclusoes` nunca são tocados. Sem o SQL aplicado, a rotina só registra `retencao_auditoria_falhou` no log.
- **Aceite (Política e Termos):** páginas públicas `/privacidade` e `/termos`; tela `/aceite`. **Desligada por padrão.** Variáveis (Railway > app > Variables): `ACEITE_OBRIGATORIO=1` liga a trava; `TEXTOS_REVISADOS=1` tira o aviso "texto em revisão jurídica". **Não definir nenhuma das duas na produção até o advogado revisar e o Diego aprovar.**
- Versão dos textos: `legal_versoes.py` (subir o número pede novo aceite).
- **Fontes locais** (`static/fonts`): sem SQL, vão junto.
- Ordem sugerida: SQL no dev → publicar dev → testar → (só com aprovação) SQL na produção → PR para `producao`.

## Rotina diária (agendador) na produção
**Situação conferida (leitura, 21/12/2026): não existe agendador na produção** (só os serviços Postgres e app-producao; sem cron). Por isso, hoje NÃO rodam: a exclusão definitiva de espaços após os 15 dias, a limpeza do histórico de 12 meses e os lembretes de vencimento.
- `rotina_diaria.py` (só biblioteca padrão) chama `/exclusao/tarefa` e depois `/tarefas/lembretes`, com `CRON_SECRET`; sai com 1 se algo falhar (a Railway marca a execução como falha) e nunca imprime o segredo.
- **Criar na Railway (projeto HUB-J FLUX Produção, ambiente production):** + New > GitHub Repo `hubj-web/HUBJ-FLUX`, branch `producao`, nome `rotina-diaria`. Em Settings > Deploy: Custom Start Command `python rotina_diaria.py` e Cron Schedule `0 9 * * *` (09:00 UTC = 06:00 de Brasília). Sem domínio público. Variáveis por referência (sem copiar segredo): `APP_BASE_URL=${{app-producao.APP_BASE_URL}}` e `CRON_SECRET=${{app-producao.CRON_SECRET}}`.
- Conferir: abrir os logs da execução; esperado `rotina_diaria /exclusao/tarefa: OK (...)` e `rotina_diaria /tarefas/lembretes: OK (...)`.
- Antes de ligar, ver o efeito dos lembretes (nunca rodaram em produção): `SELECT count(*) FROM lembretes_vencimento WHERE ativo;` e `SELECT organizacao_id FROM espaco_modulos WHERE modulo = 'contas_pagar_receber' AND ativo;`
- Suporte temporário (acesso com autorização do usuário): ADIADO por decisão do Diego.

## IA em modo agregado (piloto) — pacote "IA agregada"
**Aprovado pelo Diego:** IA opcional, ligada só pelo administrador do espaço, **desligada por padrão**; para a Anthropic vão só totais por categoria/mês e percentuais calculados no servidor; limite de 100 usos/mês por espaço; sem feedback que envie conversa.
- **SQL (1 bloco, ANTES do código; primeiro no dev; backup antes):** `ia_agregada_em_blocos.sql` (cria a tabela vazia `ia_uso`). Conferir com `ia_agregada_verificar.sql` (existe = true, linhas = 0). Desfazer: `ia_agregada_desfazer.sql`. **Na produção, só depois da promoção aprovada.**
- **O que mudou no app:** `ia_agregada.py` (único caminho até a Anthropic); assistente do Mês e Mentor só com perguntas prontas (sem campo de texto); análise automática removida; "Ver o que é enviado" mostra o JSON real; opt-in com confirmação, só `admin_cliente`, só com chave no servidor, registrado no histórico (`ia_ligada`/`ia_desligada`, sem conteúdo). O Mentor deixou de enviar contas, lançamentos e compras.
- **Textos:** Política e Termos versão 1.1 (IA opcional, 30 dias na Anthropic, EUA, sem treino por padrão) e Termo do piloto em `/piloto` (1 página). Como o aceite está desligado na produção (`ACEITE_OBRIGATORIO` indefinida), a mudança de versão não trava ninguém.
- **Chave da IA na produção: NÃO definir `ANTHROPIC_API_KEY`** até aprovação separada e rotação dos segredos. Sem chave, a IA não liga (o botão recusa) e nada é enviado.
- Variável opcional `IA_LIMITE_MES` só pode DIMINUIR o limite (teto fixo de 100 no código).
- Ordem: SQL no dev → publicar dev → testar com dados fictícios (ligar a IA no dev exige uma chave de teste; sem chave a tela explica) → só com aprovação: SQL na produção → PR para `producao`.

## Compras detalhadas (cupons) — etapas 1 e 2
**O que é:** o cupom é só o DETALHE de um gasto que já existe (lançamento ou compra de cartão). Não cria gasto, não altera valor, categoria, fatura nem total; a diferença entre cupom e gasto aparece só como aviso. Sem IA: nada do cupom sai do app.
- **SQL (3 tabelas novas e vazias, ANTES do código; primeiro no dev; backup antes):** `compras_detalhadas_em_blocos.sql` (5 blocos, um por vez no Railway Data > Query). Conferir com `compras_detalhadas_verificar.sql` (3 linhas, todas com linhas = 0). Desfazer: `compras_detalhadas_desfazer.sql`. **Na produção, só depois de aprovação.** Não toca em nenhuma tabela existente.
- **App:** `/compras` (lista), `/compras/novo` (colar itens ou enviar .csv; coluna de CPF/documento é ignorada), `/compras/<id>` (itens, gasto ligado, sugestões por data ±3 dias), `/compras/comparar` (duas compras, preço por kg/L/unidade, variação %) e pareamento lembrado por espaço (`cupom_grupos`). Atalho "Ver itens do cupom" no extrato.
- **Acesso:** grupo "Compras detalhadas" nos perfis (Completo e Personalizado; Essencial não). Super Admin recebe 403. Exportação e exclusão de espaço já cobrem as 3 tabelas.
- **Fatura reimportada:** se a fatura do cartão for reimportada, o vínculo do cupom com a compra do cartão se desfaz (o cupom e os itens ficam); basta ligar de novo.
- **Fora do pacote (NÃO construído):** leitura de foto do cupom por IA. Contraria a regra aprovada (só totais agregados) e exige aprovação expressa do Diego + novo texto da Política/Termos (versão 1.2).

## Lista de compras compartilhada — etapa 1 (lista, assumir, marcar, finalizar sem cupom)
- **SQL (ANTES do código; dev primeiro; backup antes; só depois do SQL de Compras detalhadas):** `lista_compras_em_blocos.sql` (7 blocos, um por vez). Conferir com `lista_compras_verificar.sql` (esperado: listas_compras 0, lista_itens 0, cupons_colunas_novas 3, cupons_origem_ok true, indices 4). Desfazer: `lista_compras_desfazer.sql` (recusa sozinho se já houver cupom de origem nova). Cria 2 tabelas vazias e acrescenta 3 colunas a `cupons`; os cupons existentes viram `confirmado`.
- **Fluxo:** `/listas`: criar (itens sugeridos das compras confirmadas; digitar é reserva) → assumir (atômico; fica salvo o comprador) → marcar com um toque (pego / não encontrado; só o comprador) → item fora da lista → finalizar sem cupom. Preço nunca é pedido. Liberar compra: comprador ou administrador. Mesmo grupo de acesso de "Compras detalhadas". Super Admin 403. Auditoria: `lista_assumida`, `lista_finalizada` (sem conteúdo).
- **Etapa 2 (não construída):** cupom por QR/URL/chave (MG), XML e PDF sem IA; foto com extração automática atrás de trava DESLIGADA (precisa de OK expresso do Diego + Política/Termos 1.2). Tudo entra como `rascunho` e só vira `confirmado` após conferência.

## Migrações automáticas (a partir da Lista de compras)
- O SQL de cada mudança fica em `migracoes/NNN_nome.sql` e é aplicado **sozinho** quando o app sobe (`gunicorn.conf.py` chama `migrar.py` em cada worker antes do primeiro pedido; a trava do Postgres deixa só um aplicar), no dev e na produção.
- Cada arquivo roda uma vez, numa transação só, e fica registrado em `migracoes_aplicadas` (nome + SHA-256). Arquivo já aplicado não pode ser alterado: crie o próximo número.
- Se um SQL falhar, ele é desfeito por inteiro, o app sobe com o que já existia e `/saude` responde **503** com `"migracoes": "falhou"` e o motivo em `migracoes_erro` (sem dados). O log também mostra `migracoes: ERRO: <arquivo>`. Com a verificação de saúde do Coolify ligada em `/saude`, o Coolify mantém a versão anterior.
- `/saude` mostra `"migracoes"`: `ok`, `falhou`, `desligadas` ou `nao_rodou` (este último = o comando de início não passou pelo `gunicorn.conf.py`).
- `MIGRAR_NA_SUBIDA=0` desliga a aplicação na subida. `python migrar.py --pendentes` mostra o que falta sem gravar.
- Backup antes de promover continua obrigatório: backup diário do Postgres no Coolify (dev e produção).
- Depois de publicar, conferir `https://<domínio>/saude`: `status ok`, `migracoes ok` e `versao` = commit (no Coolify a versão vem de `SOURCE_COMMIT`).
- Já entram assim: `001_compras_detalhadas.sql` e `002_lista_compras.sql` (iguais aos arquivos em blocos; podem rodar sobre um banco que já tem o SQL aplicado à mão).
- **Atenção (Coolify):** no dev, o app em execução conecta com `sslmode="prefer"` (o banco do Coolify não usa SSL), embora o `db.py` do repositório diga `require`: algum passo do ambiente troca essa linha. Por isso o migrador conecta pelo `db.get_conn()` do próprio app. Não mude a linha de conexão do `db.py` sem conferir o Coolify.

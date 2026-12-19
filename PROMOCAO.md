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

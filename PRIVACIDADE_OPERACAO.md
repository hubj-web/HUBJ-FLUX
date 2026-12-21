# Privacidade: rotinas e prazos (operação)

| Dado | Onde | Prazo | Quem/como apaga |
|---|---|---|---|
| Dados do espaço | Banco | Até o administrador pedir a exclusão (+15 dias de arrependimento) | Rotina diária (`exclusao.executar_vencidas`) |
| Histórico de acesso (`auditoria`) | Banco | 12 meses | Rotina diária (`retencao.limpar_auditoria`), com exceção controlada no banco |
| Aceites (`aceites`) | Banco | Enquanto a conta existir | Imutável |
| Registro de exclusão (`exclusoes`) | Banco | Sem limpeza automática (só contagens, sem valores) | Imutável por convenção; decidir prazo se necessário |
| Backups automáticos (produção) | Railway | Diário 6 dias · Semanal 27 dias · Mensal 89 dias | Expiram sozinhos |
| Backups manuais `pre-migracao-dev` e `pre-migracao-prod` | Railway | 60 dias (criados em 20/12/2026: apagar a partir de 18/02/2027) | Manual, só com autorização do Diego |
| Conteúdo enviado à IA (Anthropic, só se o administrador ligar) | Anthropic (EUA) | Até 30 dias (padrão da API comercial; sem treino por padrão). Só totais por categoria/mês e percentuais | Apagado pela Anthropic; o app não guarda cópia além da resposta no espaço |
| Uso mensal da IA (`ia_uso`) | Banco | Enquanto o espaço existir (só um contador por mês) | Some com o espaço |
| Logs técnicos | Railway | Visíveis 7 a 30 dias (por plano); o suporte da Railway informa que são apagados em até 90 dias e não podem ser apagados antes | Automático. Sem valores financeiros |

Fontes dos prazos de log: docs.railway.com/reference/logging (7 dias Hobby, 30 Pro, até 90 Enterprise) e respostas do suporte da Railway em station.railway.com (armazenamento de 90 dias). A página de planos e o suporte divergem entre "visibilidade" e "apagamento": tratar 90 dias como teto e conferir se mudar de plano.
Backups de dev que contêm dado real: só apagar depois da limpeza do dev (passo 8) e com autorização.

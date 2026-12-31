-- Configuração inicial obrigatória do administrador do espaço.
-- Bloco 1: tabela nova com os passos confirmados (vazia) e 2 colunas novas nas preferências. Não mexe em nenhum dado existente.
-- Bloco 2: espaço sem linha de preferências ganha a sua (com os valores padrão).
-- Bloco 3 (transição): espaço que já está em uso fica marcado como configurado, para ninguém ficar preso.
--   "Em uso" = já concluiu a configuração antes, ou tem algum lançamento, fatura, conta bancária, cartão ou pessoa cadastrada.
--   As formas de pagamento e as categorias não contam, porque todo espaço já nasce com as padrão.
-- Pode rodar de novo sem efeito. Desfazer manual (não volta a transição; quem foi marcado continua marcado):
--   DROP TABLE setup_passos; ALTER TABLE organizacoes_preferencias DROP COLUMN IF EXISTS setup_concluido_em, DROP COLUMN IF EXISTS setup_concluido_por, DROP COLUMN IF EXISTS setup_transicao;
CREATE TABLE IF NOT EXISTS setup_passos (organizacao_id BIGINT NOT NULL REFERENCES organizacoes(id) ON DELETE CASCADE,
  passo VARCHAR(12) NOT NULL CHECK (passo IN ('pagamento','categorias','cartoes','pessoas')),
  escolha VARCHAR(12) NOT NULL CHECK (escolha IN ('confirmado','so_pix','sem_cartao','so_eu')),
  confirmado_por BIGINT REFERENCES usuarios(id) ON DELETE SET NULL, confirmado_em TIMESTAMPTZ NOT NULL DEFAULT now(),
  PRIMARY KEY (organizacao_id, passo));
ALTER TABLE organizacoes_preferencias ADD COLUMN IF NOT EXISTS setup_concluido_em TIMESTAMPTZ,
  ADD COLUMN IF NOT EXISTS setup_concluido_por BIGINT REFERENCES usuarios(id) ON DELETE SET NULL,
  ADD COLUMN IF NOT EXISTS setup_transicao BOOLEAN NOT NULL DEFAULT false;

INSERT INTO organizacoes_preferencias (organizacao_id)
  SELECT o.id FROM organizacoes o WHERE NOT EXISTS (SELECT 1 FROM organizacoes_preferencias p WHERE p.organizacao_id = o.id);

UPDATE organizacoes_preferencias p SET setup_concluido = true, setup_transicao = true, setup_concluido_em = COALESCE(p.setup_concluido_em, now())
  WHERE p.setup_concluido_em IS NULL AND (
        p.setup_concluido
     OR EXISTS (SELECT 1 FROM lancamentos l WHERE l.organizacao_id = p.organizacao_id)
     OR EXISTS (SELECT 1 FROM contas_bancarias c WHERE c.organizacao_id = p.organizacao_id)
     OR EXISTS (SELECT 1 FROM cartoes c WHERE c.organizacao_id = p.organizacao_id)
     OR EXISTS (SELECT 1 FROM pessoas pe WHERE pe.organizacao_id = p.organizacao_id));

-- Configuração inicial obrigatória do administrador do espaço.
-- Bloco 1: tabela nova com os passos confirmados (vazia) e 2 colunas novas nas preferências. Não mexe em nenhum dado existente.
-- Bloco 2: espaço sem linha de preferências ganha a sua (com os valores padrão).
-- Bloco 3 (transição): todo espaço que já existe fica marcado como configurado (escolha do Diego em 31/12).
--   Só os espaços criados depois desta migração passam pela configuração obrigatória.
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

UPDATE organizacoes_preferencias p SET setup_transicao = NOT p.setup_concluido, setup_concluido = true,
       setup_concluido_em = COALESCE(p.setup_concluido_em, now())
  WHERE p.setup_concluido_em IS NULL;

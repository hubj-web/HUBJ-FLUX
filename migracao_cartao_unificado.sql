-- Ticket 3.3: cartão unificado (fatura por período, pagamento de fatura, série de parcelas com desfazer).
-- Seguro rodar mais de uma vez. NÃO altera nenhum lançamento existente: as colunas novas nascem vazias (NULL),
-- e lançamentos antigos continuam sendo contados exatamente como antes.
ALTER TABLE lancamentos ADD COLUMN IF NOT EXISTS fatura_mes CHAR(7);
ALTER TABLE lancamentos ADD COLUMN IF NOT EXISTS conciliado_fatura_id BIGINT REFERENCES faturas(id) ON DELETE SET NULL;
CREATE INDEX IF NOT EXISTS idx_lancamentos_cartao_fatura ON lancamentos (cartao_id, fatura_mes) WHERE fatura_mes IS NOT NULL;

CREATE TABLE IF NOT EXISTS pagamentos_fatura (
  id BIGSERIAL PRIMARY KEY,
  organizacao_id BIGINT NOT NULL REFERENCES organizacoes(id) ON DELETE CASCADE,
  cartao_id BIGINT NOT NULL REFERENCES cartoes(id) ON DELETE RESTRICT,
  mes_referencia CHAR(7) NOT NULL,
  conta_bancaria_id BIGINT NOT NULL REFERENCES contas_bancarias(id) ON DELETE RESTRICT,
  valor NUMERIC(12,2) NOT NULL CHECK (valor > 0),
  data DATE NOT NULL,
  descricao VARCHAR(200),
  criado_por BIGINT REFERENCES usuarios(id) ON DELETE SET NULL,
  criado_em TIMESTAMPTZ NOT NULL DEFAULT now()
);
CREATE INDEX IF NOT EXISTS idx_pagamentos_fatura_cartao ON pagamentos_fatura (cartao_id, mes_referencia);
CREATE INDEX IF NOT EXISTS idx_pagamentos_fatura_conta ON pagamentos_fatura (conta_bancaria_id);

CREATE TABLE IF NOT EXISTS lancamentos_lixeira (
  id BIGSERIAL PRIMARY KEY,
  organizacao_id BIGINT NOT NULL REFERENCES organizacoes(id) ON DELETE CASCADE,
  dados JSONB NOT NULL,
  excluido_por BIGINT REFERENCES usuarios(id) ON DELETE SET NULL,
  excluido_em TIMESTAMPTZ NOT NULL DEFAULT now(),
  restaurado_em TIMESTAMPTZ
);

-- COMO REVERTER (só apaga o que este ticket criou; lançamentos continuam intactos):
-- DROP TABLE IF EXISTS lancamentos_lixeira; DROP TABLE IF EXISTS pagamentos_fatura;
-- DROP INDEX IF EXISTS idx_lancamentos_cartao_fatura;
-- ALTER TABLE lancamentos DROP COLUMN IF EXISTS conciliado_fatura_id; ALTER TABLE lancamentos DROP COLUMN IF EXISTS fatura_mes;

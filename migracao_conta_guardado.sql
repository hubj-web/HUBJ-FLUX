-- Ticket 4: dinheiro guardado (fora do "disponível para gastar").
-- Seguro rodar mais de uma vez. Não mexe em lançamentos nem em saldos.
ALTER TABLE contas_bancarias ADD COLUMN IF NOT EXISTS guardado BOOLEAN NOT NULL DEFAULT false;
-- Só marca como guardadas as contas que JÁ são poupança ou investimento. Dá para mudar conta a conta em Configurações > Contas.
UPDATE contas_bancarias SET guardado = true WHERE tipo IN ('poupanca', 'investimento') AND guardado = false;

-- COMO REVERTER: ALTER TABLE contas_bancarias DROP COLUMN IF EXISTS guardado;

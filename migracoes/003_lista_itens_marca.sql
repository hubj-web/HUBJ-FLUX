-- Lista de compras: marca opcional em cada item (a quantidade e a unidade já existiam na tabela; agora aparecem na tela).
-- Só acrescenta uma coluna vazia; não toca em nenhum dado. Pode rodar de novo sem efeito.
-- Desfazer manual: ALTER TABLE lista_itens DROP COLUMN IF EXISTS marca;
ALTER TABLE lista_itens ADD COLUMN IF NOT EXISTS marca VARCHAR(80);

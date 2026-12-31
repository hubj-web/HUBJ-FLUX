-- Lista de compras: o campo "marca" do item vira "observação" (texto livre: a marca ou qualquer outra informação), até 160 letras.
-- O que já estava escrito como marca continua lá, agora como observação. Pode rodar de novo sem efeito.
-- Desfazer manual: ALTER TABLE lista_itens RENAME COLUMN observacao TO marca;
DO $$
BEGIN
  IF EXISTS (SELECT 1 FROM information_schema.columns WHERE table_schema = current_schema() AND table_name = 'lista_itens' AND column_name = 'marca')
     AND NOT EXISTS (SELECT 1 FROM information_schema.columns WHERE table_schema = current_schema() AND table_name = 'lista_itens' AND column_name = 'observacao') THEN
    ALTER TABLE lista_itens RENAME COLUMN marca TO observacao;
  ELSIF EXISTS (SELECT 1 FROM information_schema.columns WHERE table_schema = current_schema() AND table_name = 'lista_itens' AND column_name = 'marca') THEN
    -- as duas existem (banco preparado à mão): o que só estiver na marca passa para a observação, e a marca sai
    UPDATE lista_itens SET observacao = LEFT(marca, 160) WHERE observacao IS NULL AND marca IS NOT NULL;
    ALTER TABLE lista_itens DROP COLUMN marca;
  END IF;
END $$;
ALTER TABLE lista_itens ADD COLUMN IF NOT EXISTS observacao VARCHAR(160);
ALTER TABLE lista_itens ALTER COLUMN observacao TYPE VARCHAR(160);

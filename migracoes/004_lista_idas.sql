-- Lista de compras em várias idas: a lista é o plano; cada ida tem mercado, comprador, data e as próprias marcações.
-- Só uma ida em andamento por lista. A lista fica aberta enquanto houver item pendente; quem a criou (ou o administrador) encerra,
-- e o que sobrou pode ir para a próxima lista. Cria 2 tabelas e acrescenta colunas vazias; os dados existentes são preservados
-- e as compras já assumidas viram a "ida 1" da sua lista. Pode rodar de novo sem efeito.
-- Desfazer manual: DROP TABLE lista_marcas; ALTER TABLE cupons DROP COLUMN IF EXISTS ida_id; ALTER TABLE lista_itens DROP COLUMN IF EXISTS ida_id,
--   DROP COLUMN IF EXISTS levado_para_lista_id; ALTER TABLE listas_compras DROP COLUMN IF EXISTS lista_origem_id; DROP TABLE lista_idas;
CREATE TABLE IF NOT EXISTS lista_idas (id BIGSERIAL PRIMARY KEY, lista_id BIGINT NOT NULL REFERENCES listas_compras(id) ON DELETE CASCADE, numero INT NOT NULL, mercado VARCHAR(120), comprador_id BIGINT REFERENCES usuarios(id) ON DELETE SET NULL, status VARCHAR(12) NOT NULL DEFAULT 'em_compra' CHECK (status IN ('em_compra','finalizada')), iniciada_em TIMESTAMPTZ NOT NULL DEFAULT now(), finalizada_em TIMESTAMPTZ, UNIQUE (lista_id, numero));
CREATE UNIQUE INDEX IF NOT EXISTS uq_lista_idas_em_compra ON lista_idas (lista_id) WHERE status = 'em_compra';
CREATE TABLE IF NOT EXISTS lista_marcas (id BIGSERIAL PRIMARY KEY, ida_id BIGINT NOT NULL REFERENCES lista_idas(id) ON DELETE CASCADE, item_id BIGINT NOT NULL REFERENCES lista_itens(id) ON DELETE CASCADE, estado VARCHAR(14) NOT NULL CHECK (estado IN ('pego','nao_encontrado')), marcado_por BIGINT REFERENCES usuarios(id) ON DELETE SET NULL, marcado_em TIMESTAMPTZ NOT NULL DEFAULT now(), UNIQUE (ida_id, item_id));
ALTER TABLE listas_compras ADD COLUMN IF NOT EXISTS lista_origem_id BIGINT REFERENCES listas_compras(id) ON DELETE SET NULL;
ALTER TABLE lista_itens ADD COLUMN IF NOT EXISTS ida_id BIGINT REFERENCES lista_idas(id) ON DELETE SET NULL, ADD COLUMN IF NOT EXISTS levado_para_lista_id BIGINT REFERENCES listas_compras(id) ON DELETE SET NULL;
ALTER TABLE cupons ADD COLUMN IF NOT EXISTS ida_id BIGINT REFERENCES lista_idas(id) ON DELETE SET NULL;
CREATE INDEX IF NOT EXISTS idx_lista_idas_lista ON lista_idas (lista_id, numero);
-- compras já assumidas antes desta versão viram a ida 1 (só onde ainda não há ida)
INSERT INTO lista_idas (lista_id, numero, mercado, comprador_id, status, iniciada_em, finalizada_em)
  SELECT l.id, 1, l.mercado, l.comprador_id, CASE WHEN l.status = 'em_compra' THEN 'em_compra' ELSE 'finalizada' END, l.assumida_em,
         CASE WHEN l.status = 'em_compra' THEN NULL ELSE COALESCE(l.finalizada_em, l.assumida_em) END
  FROM listas_compras l WHERE l.assumida_em IS NOT NULL AND NOT EXISTS (SELECT 1 FROM lista_idas i WHERE i.lista_id = l.id);
UPDATE lista_itens it SET ida_id = i.id FROM lista_idas i
  WHERE i.lista_id = it.lista_id AND i.numero = 1 AND it.ida_id IS NULL AND (it.estado <> 'pendente' OR it.fora_da_lista);
INSERT INTO lista_marcas (ida_id, item_id, estado, marcado_por, marcado_em)
  SELECT it.ida_id, it.id, it.estado, it.marcado_por, COALESCE(it.marcado_em, now()) FROM lista_itens it
  WHERE it.ida_id IS NOT NULL AND it.estado <> 'pendente' ON CONFLICT (ida_id, item_id) DO NOTHING;

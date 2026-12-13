-- HB-031, the compatible case: an added nullable column. The previous
-- release never names it, so it reads and writes the table as before.
ALTER TABLE records ADD COLUMN note TEXT;

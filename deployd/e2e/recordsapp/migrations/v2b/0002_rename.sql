-- HB-031, the incompatible case: a renamed column. The previous release
-- names seq, which no longer exists, so it can neither read nor write.
ALTER TABLE records RENAME COLUMN seq TO sequence;

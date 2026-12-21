CREATE TABLE relay_mail (
  seq INTEGER PRIMARY KEY,
  route TEXT NOT NULL CHECK(length(route) = 64),
  request_id TEXT NOT NULL CHECK(length(request_id) = 36),
  state INTEGER NOT NULL CHECK(state IN (0, 1, 2)),
  expires INTEGER NOT NULL,
  box_size INTEGER NOT NULL CHECK(box_size BETWEEN 0 AND 12582912),
  write_id TEXT,
  UNIQUE(route, request_id)
);
--> statement-breakpoint
CREATE INDEX relay_queue ON relay_mail(route, state, seq);
--> statement-breakpoint
CREATE INDEX relay_expiry ON relay_mail(expires);
--> statement-breakpoint
CREATE TABLE relay_chunks (
  seq INTEGER NOT NULL REFERENCES relay_mail(seq) ON DELETE CASCADE,
  part INTEGER NOT NULL CHECK(part BETWEEN 0 AND 11),
  body TEXT NOT NULL CHECK(length(body) BETWEEN 1 AND 1048576),
  PRIMARY KEY(seq, part)
) WITHOUT ROWID;

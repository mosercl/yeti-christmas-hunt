CREATE TABLE IF NOT EXISTS events (
  id TEXT NOT NULL, kind TEXT NOT NULL CHECK(kind IN ('start','finish')),
  season TEXT NOT NULL, edition TEXT NOT NULL, game TEXT NOT NULL,
  day TEXT NOT NULL, seconds INTEGER, score INTEGER,
  PRIMARY KEY(id, kind)
);
CREATE INDEX IF NOT EXISTS events_season ON events(season, edition, game, day);

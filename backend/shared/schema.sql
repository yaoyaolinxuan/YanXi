-- SQLite connections that write shared data should set PRAGMA foreign_keys=ON.
CREATE TABLE IF NOT EXISTS blocks (
    paper_id TEXT NOT NULL REFERENCES papers(id), id TEXT NOT NULL,
    page INTEGER NOT NULL CHECK(page > 0), bbox TEXT NOT NULL, kind TEXT NOT NULL,
    img TEXT, en TEXT NOT NULL DEFAULT '', zh TEXT NOT NULL DEFAULT '',
    notes TEXT NOT NULL DEFAULT '[]', PRIMARY KEY(paper_id, id)
);
CREATE TABLE IF NOT EXISTS summaries (
    paper_id TEXT PRIMARY KEY REFERENCES papers(id), items TEXT NOT NULL DEFAULT '[]'
);
CREATE TABLE IF NOT EXISTS reviews (
    paper_id TEXT PRIMARY KEY REFERENCES papers(id), forum_url TEXT,
    reviews TEXT NOT NULL DEFAULT '[]', meta TEXT, decision TEXT
);

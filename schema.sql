-- Run this once against your Neon database before starting the bot.

CREATE TABLE IF NOT EXISTS vault_entries (
    id SERIAL PRIMARY KEY,
    label TEXT NOT NULL,                  -- a friendly name you choose, e.g. "Main IG"
    username_enc BYTEA NOT NULL,          -- encrypted Instagram username
    password_enc BYTEA NOT NULL,          -- encrypted Instagram password
    followers INTEGER,                    -- manually entered, optional
    following INTEGER,                    -- manually entered, optional
    posts INTEGER,                        -- manually entered, optional
    verified BOOLEAN DEFAULT FALSE,       -- manually entered, optional
    photo_file_id TEXT,                   -- Telegram file_id of a photo you send in, optional
    created_at TIMESTAMPTZ DEFAULT now()
);

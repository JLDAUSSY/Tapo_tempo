-- Exécuter ce script dans l'éditeur SQL de votre projet Supabase (SQL Editor > New query)

-- 1. Sauvegarde de la configuration et de l'état (survit aux redémarrages Render)
CREATE TABLE IF NOT EXISTS public.app_state (
    id INTEGER PRIMARY KEY,
    data JSONB NOT NULL DEFAULT '{}'::jsonb,
    updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

-- 2. Journal des actions sur la prise Tapo
CREATE TABLE IF NOT EXISTS public.tapo_logs (
    id BIGSERIAL PRIMARY KEY,
    recorded_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    device_alias TEXT,
    tempo_color TEXT,
    action_taken TEXT,
    plug_on BOOLEAN,
    details TEXT
);

CREATE INDEX IF NOT EXISTS idx_tapo_logs_recorded_at
    ON public.tapo_logs (recorded_at DESC);

GRANT ALL ON TABLE public.app_state TO service_role;
GRANT ALL ON TABLE public.tapo_logs TO service_role;
GRANT USAGE, SELECT ON SEQUENCE public.tapo_logs_id_seq TO service_role;

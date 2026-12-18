create table if not exists public.reports (
  id text primary key,
  received_utc timestamptz not null,
  report_json jsonb not null,
  triage_json jsonb not null default '{}'::jsonb
);

create index if not exists reports_received_utc_idx
  on public.reports (received_utc desc);

insert into storage.buckets (id, name, public)
values ('report-images', 'report-images', false)
on conflict (id) do nothing;

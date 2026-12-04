-- Per-user daily count of "Ask the data" requests, for the cap in tabush.api.llm.
-- Apply with `supabase db push` or paste into the Supabase SQL editor.

create table if not exists public.llm_usage (
  user_id uuid not null references auth.users (id) on delete cascade,
  day date not null,
  requests integer not null default 0,
  primary key (user_id, day)
);

comment on table public.llm_usage is
  'Assistant requests per user per day (Brasília time). Written only by consume_llm_request().';

-- Row-level security: a user can read their own usage and nothing else. There are no
-- insert, update or delete policies, so rows change only through the function below.
alter table public.llm_usage enable row level security;

drop policy if exists "Users read their own usage" on public.llm_usage;
create policy "Users read their own usage" on public.llm_usage
  for select to authenticated
  using ((select auth.uid()) = user_id);

-- Counts one request for the signed-in user and returns their total for today. Runs as
-- the table owner (security definer) but only ever touches the caller's own row, taken
-- from their verified token. Anonymous callers get an error.
create or replace function public.consume_llm_request()
returns integer
language plpgsql
security definer
set search_path = ''
as $$
declare
  uid uuid := auth.uid();
  today date := (now() at time zone 'America/Sao_Paulo')::date;
  total integer;
begin
  if uid is null then
    raise exception 'not signed in' using errcode = '28000';
  end if;
  insert into public.llm_usage as u (user_id, day, requests)
  values (uid, today, 1)
  on conflict (user_id, day) do update set requests = u.requests + 1
  returning u.requests into total;
  return total;
end;
$$;

revoke all on function public.consume_llm_request() from public, anon;
grant execute on function public.consume_llm_request() to authenticated;

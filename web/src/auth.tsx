// Sign-in with Supabase Auth (project in São Paulo). Off when supabaseUrl is empty, so
// local dev and the docs site's mock run without accounts. The pilot is invite-only:
// accounts are created in the Supabase dashboard and sign-ups are switched off there.
import { createClient, type Session, type SupabaseClient } from "@supabase/supabase-js";
import { createContext, useContext, useEffect, useState, type ReactNode } from "react";
import { config } from "./config";

export const supabase: SupabaseClient | null =
  config.supabaseUrl && config.supabaseAnonKey
    ? createClient(config.supabaseUrl, config.supabaseAnonKey, {
        auth: { flowType: "pkce", persistSession: true, autoRefreshToken: true, detectSessionInUrl: true },
      })
    : null;

export const authEnabled = supabase !== null;

/** Headers that identify the signed-in user to our own services (the Claude gateway). */
export async function authHeaders(): Promise<Record<string, string>> {
  if (!supabase) return {};
  const { data } = await supabase.auth.getSession();
  return data.session ? { authorization: `Bearer ${data.session.access_token}` } : {};
}

interface AuthCtx {
  enabled: boolean;
  /** undefined while the stored session is being read. */
  session: Session | null | undefined;
  signOut: () => Promise<void>;
}

const Ctx = createContext<AuthCtx>({ enabled: false, session: null, signOut: async () => {} });

export function AuthProvider({ children }: { children: ReactNode }) {
  const [session, setSession] = useState<Session | null | undefined>(authEnabled ? undefined : null);
  useEffect(() => {
    if (!supabase) return;
    supabase.auth.getSession().then(({ data }) => setSession(data.session));
    const { data } = supabase.auth.onAuthStateChange((_event, s) => setSession(s));
    return () => data.subscription.unsubscribe();
  }, []);
  const signOut = async () => {
    await supabase?.auth.signOut();
  };
  return <Ctx.Provider value={{ enabled: authEnabled, session, signOut }}>{children}</Ctx.Provider>;
}

export const useAuth = () => useContext(Ctx);

/** Where sign-in links and Google send the user back to: the app's own root. */
export const returnUrl = () => new URL(import.meta.env.BASE_URL, window.location.origin).toString();

/** Supabase's error messages, in the words a credit officer would use. */
export function signInErrorText(message: string): string {
  if (/signups? not allowed|user not found/i.test(message)) {
    return "There is no Tabush account for this email yet. Ask your Tabush contact for an invite.";
  }
  if (/rate limit|security purposes|too many/i.test(message)) {
    return "Too many sign-in emails in a short time. Wait a minute, then try again.";
  }
  if (/invalid.*email|email.*invalid/i.test(message)) return "That doesn't look like an email address.";
  return message;
}

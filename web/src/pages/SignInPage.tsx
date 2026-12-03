import { useState, type FormEvent } from "react";
import { Mail, ShieldCheck } from "lucide-react";
import { returnUrl, signInErrorText, supabase } from "../auth";
import { Button, Callout, TextField } from "../ui";
import { Landscape } from "../ui/Landscape";
import { Logo } from "../ui/Logo";

type State = { kind: "idle" } | { kind: "sending" } | { kind: "sent"; email: string } | { kind: "error"; message: string };

// Who: a credit officer opening Tabush for the first time from an invite.
// Decision: none yet; the page only has to get them in quickly and safely.
export function SignInPage() {
  const [email, setEmail] = useState("");
  const [state, setState] = useState<State>({ kind: "idle" });

  async function sendLink(e: FormEvent) {
    e.preventDefault();
    if (!supabase || !email.trim()) return;
    setState({ kind: "sending" });
    const { error } = await supabase.auth.signInWithOtp({
      email: email.trim(),
      options: { emailRedirectTo: returnUrl(), shouldCreateUser: false },
    });
    setState(error ? { kind: "error", message: signInErrorText(error.message) } : { kind: "sent", email: email.trim() });
  }

  async function google() {
    if (!supabase) return;
    const { error } = await supabase.auth.signInWithOAuth({ provider: "google", options: { redirectTo: returnUrl() } });
    if (error) setState({ kind: "error", message: signInErrorText(error.message) });
  }

  return (
    <main id="main" className="signin">
      <div className="signin__card ui-card">
        <Landscape height={140} className="signin__art" />
        <div className="signin__body">
          <Logo />
          <div className="stack-2">
            <h1 className="signin__title">Sign in to Tabush</h1>
            <p className="signin__lead">Check rural properties for compliance and climate risk before you lend.</p>
          </div>

          {state.kind === "sent" ? (
            <div className="stack-3">
              <Callout tone="success" title="Check your email">
                We sent a sign-in link to <strong>{state.email}</strong>. It works once and expires in an hour.
              </Callout>
              <Button variant="ghost" onClick={() => setState({ kind: "idle" })}>Use a different email</Button>
            </div>
          ) : (
            <>
              <form className="stack-3" onSubmit={sendLink}>
                <TextField
                  label="Work email"
                  type="email"
                  autoComplete="email"
                  required
                  placeholder="name@cooperativa.coop.br"
                  value={email}
                  onChange={(e) => setEmail(e.target.value)}
                />
                <Button type="submit" variant="primary" icon={Mail} disabled={state.kind === "sending" || !email.trim()}>
                  {state.kind === "sending" ? "Sending…" : "Email me a sign-in link"}
                </Button>
              </form>
              <div className="signin__or" role="separator">or</div>
              <Button onClick={google}>Continue with Google</Button>
              {state.kind === "error" && <Callout tone="danger" title="Couldn't sign you in">{state.message}</Callout>}
            </>
          )}

          <p className="signin__note">
            <ShieldCheck size={14} aria-hidden /> Tabush is invite-only during the pilot. Accounts are stored in Brazil (São Paulo).
          </p>
        </div>
      </div>
    </main>
  );
}

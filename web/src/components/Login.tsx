// Signing in, where the page goes straight to the Runtime (direct.ts).

import { useState, type FormEvent } from "react";

export function Login({ signIn }: { signIn: (user: string, password: string) => Promise<void> }) {
  const [user, setUser] = useState("");
  const [password, setPassword] = useState("");
  const [problem, setProblem] = useState("");
  async function submit(event: FormEvent) {
    event.preventDefault();
    setProblem("");
    try {
      await signIn(user, password);
    } catch (error) {
      setProblem(`ログインできません: ${error instanceof Error ? error.message : error}`);
    }
  }
  return (
    <div id="login-screen" className="center screen">
      <form id="login" className="card" onSubmit={(event) => void submit(event)}>
        <h2>ログイン</h2>
        <label className="field">ユーザー名 <input id="login-user" autoComplete="username" required autoFocus value={user} onChange={(event) => setUser(event.target.value)} /></label>
        <label className="field">パスワード <input id="login-password" type="password" autoComplete="current-password" required value={password} onChange={(event) => setPassword(event.target.value)} /></label>
        <button className="primary" type="submit">ログイン</button>
        <p id="login-error" className="notice" role="alert">{problem}</p>
      </form>
    </div>
  );
}

import * as React from 'react';
import { ArrowRight, Loader2, Moon, Sun } from 'lucide-react';
import { login } from '../lib/api';
import { Button, Input } from './ui/primitives';

export function LoginView({
  theme,
  onToggleTheme,
  onLoggedIn,
}: {
  theme: 'light' | 'dark';
  onToggleTheme: () => void;
  onLoggedIn: () => void;
}) {
  const [username, setUsername] = React.useState('');
  const [password, setPassword] = React.useState('');
  const [submitting, setSubmitting] = React.useState(false);
  const [error, setError] = React.useState('');

  const handleSubmit = async (e: React.FormEvent) => {
    e.preventDefault();
    if (!username.trim() || !password) {
      setError('请输入账号和密码');
      return;
    }
    setError('');
    setSubmitting(true);
    try {
      await login(username.trim(), password);
      onLoggedIn();
    } catch (err) {
      setError(err instanceof Error ? err.message : '登录失败，请重试');
    } finally {
      setSubmitting(false);
    }
  };

  return (
    <div className="relative flex min-h-full flex-col items-center justify-center bg-[var(--bg-canvas)] px-4 py-12">
      <button
        type="button"
        onClick={onToggleTheme}
        aria-label="切换外观"
        className="absolute right-5 top-5 inline-flex h-8 w-8 items-center justify-center rounded-[6px] text-[var(--text-secondary)] hover:bg-[var(--bg-hover)] hover:text-[var(--text-primary)] transition-colors cursor-pointer"
      >
        {theme === 'light' ? <Moon className="h-4 w-4" /> : <Sun className="h-4 w-4" />}
      </button>

      <div className="w-full max-w-[340px]">
        <div className="mb-7">
          <div className="mb-4 inline-flex h-9 w-9 items-center justify-center rounded-[8px] bg-[#2f2e2a] text-[15px] font-semibold text-white dark:bg-[#e5e5e3] dark:text-[#191919]">
            Z
          </div>
          <h1 className="text-[22px] font-semibold tracking-tight text-[var(--text-primary)]">
            登录 zywoo 工作台
          </h1>
          <p className="mt-1 text-[13px] text-[var(--text-secondary)]">
            使用你的协作者或管理员账号继续
          </p>
        </div>

        <form onSubmit={handleSubmit} className="space-y-3.5">
          <div className="space-y-1">
            <label className="block text-[12px] font-medium text-[var(--text-secondary)]">账号</label>
            <Input
              autoFocus
              autoComplete="username"
              value={username}
              onChange={(e) => setUsername(e.target.value)}
              placeholder="输入用户名"
              className="h-9"
            />
          </div>

          <div className="space-y-1">
            <label className="block text-[12px] font-medium text-[var(--text-secondary)]">密码</label>
            <Input
              type="password"
              autoComplete="current-password"
              value={password}
              onChange={(e) => setPassword(e.target.value)}
              placeholder="输入密码"
              className="h-9"
            />
          </div>

          {error && (
            <div className="rounded-[6px] bg-[var(--status-red-soft)] px-3 py-2 text-[12.5px] text-[var(--status-red)]">
              {error}
            </div>
          )}

          <Button type="submit" variant="primary" disabled={submitting} className="mt-2 h-9 w-full">
            {submitting ? (
              <>
                <Loader2 className="h-4 w-4 animate-spin" />
                <span>登录中…</span>
              </>
            ) : (
              <>
                <span>继续</span>
                <ArrowRight className="h-3.5 w-3.5" />
              </>
            )}
          </Button>
        </form>

        <div className="mt-6 text-center">
          <a
            href="/v1/"
            className="text-[12px] text-[var(--text-tertiary)] hover:text-[var(--text-secondary)] transition-colors"
          >
            返回老版工作台界面
          </a>
        </div>
      </div>
    </div>
  );
}

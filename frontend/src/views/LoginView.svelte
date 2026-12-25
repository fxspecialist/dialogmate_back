<!-- File: frontend/src/views/LoginView.svelte -->
<script lang="ts">
  import { auth } from "../lib/auth.svelte";

  let username = $state("");
  let password = $state("");
  let localError = $state<string | null>(null);

  async function handleSubmit(event: SubmitEvent) {
    event.preventDefault();
    localError = null;
    const trimmedUser = username.trim();
    if (!trimmedUser || !password) {
      localError = "لطفاً نام کاربری و رمز عبور را وارد کنید.";
      return;
    }
    const ok = await auth.login(trimmedUser, password);
    if (ok) {
      password = "";
    }
  }
</script>

<div class="login-page">
  <div class="card login-card">
    <div class="login-header">
      <h1>{auth.tenant ? `پنل مدیریت ${auth.tenant.name}` : "پنل مدیریت DialogMate"}</h1>
      <p>برای مدیریت کاتالوگ، منوها، سرنخ‌ها و نوبت‌ها وارد شوید.</p>
    </div>

    {#if localError || auth.error}
      <div class="alert alert-error">{localError ?? auth.error}</div>
    {/if}

    <form onsubmit={handleSubmit}>
      <div class="field">
        <label for="username">نام کاربری</label>
        <input
          id="username"
          class="input"
          type="text"
          autocomplete="username"
          bind:value={username}
          disabled={auth.loading}
          required
        />
      </div>

      <div class="field">
        <label for="password">رمز عبور</label>
        <input
          id="password"
          class="input"
          type="password"
          autocomplete="current-password"
          bind:value={password}
          disabled={auth.loading}
          required
        />
      </div>

      <button class="btn btn-primary submit-btn" type="submit" disabled={auth.loading}>
        {auth.loading ? "در حال ورود..." : "ورود به پنل"}
      </button>
    </form>
  </div>
</div>

<style>
  .login-page {
    min-height: 100vh;
    display: flex;
    align-items: center;
    justify-content: center;
    padding: 1.5rem;
  }

  .login-card {
    width: 100%;
    max-width: 410px;
  }

  .login-header {
    margin-bottom: 1.25rem;
  }

  .login-header h1 {
    margin: 0 0 0.35rem;
    font-size: 1.25rem;
    color: var(--primary);
  }

  .login-header p {
    margin: 0;
    font-size: 0.88rem;
    color: var(--text-muted);
  }

  .submit-btn {
    width: 100%;
    margin-top: 0.4rem;
    padding: 0.65rem;
  }
</style>

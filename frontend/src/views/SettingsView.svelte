<!-- File: frontend/src/views/SettingsView.svelte -->
<script lang="ts">
  import { ApiError, apiRequest } from "../lib/api";
  import { auth } from "../lib/auth.svelte";
  import type { TenantSettingsResponse } from "../lib/types";

  interface LexiconRow {
    id: number;
    key: string;
    value: string;
  }

  let rowSeq = 1;
  const nextRowId = () => rowSeq++;

  let loading = $state(false);
  let saving = $state(false);
  let error = $state<string | null>(null);
  let feedback = $state<string | null>(null);

  let capabilities = $state<string[]>([]);
  let blueprints = $state<string[]>([]);
  let privacyPolicyUrl = $state("");
  let leadHandoffMinutes = $state(0);
  let lexiconRows = $state<LexiconRow[]>([]);
  let initialLexiconKeys = $state<string[]>([]);

  function applySettings(data: TenantSettingsResponse) {
    capabilities = data.capabilities ?? [];
    blueprints = data.applied_blueprints ?? [];
    privacyPolicyUrl = data.settings.privacy_policy_url ?? "";
    leadHandoffMinutes = data.settings.lead_handoff_minutes ?? 0;
    const entries = Object.entries(data.settings.lexicon ?? {});
    initialLexiconKeys = entries.map(([key]) => key);
    lexiconRows = entries.map(([key, value]) => ({
      id: nextRowId(),
      key,
      value,
    }));
  }

  async function loadSettings() {
    loading = true;
    error = null;
    try {
      const data = await apiRequest<TenantSettingsResponse>("/settings/");
      applySettings(data);
    } catch (err) {
      error = err instanceof ApiError ? err.message : "خطا در دریافت تنظیمات شرکت.";
    } finally {
      loading = false;
    }
  }

  $effect(() => {
    loadSettings();
  });

  function addLexiconRow() {
    lexiconRows = [...lexiconRows, { id: nextRowId(), key: "", value: "" }];
  }

  function removeLexiconRow(id: number) {
    lexiconRows = lexiconRows.filter((row) => row.id !== id);
  }

  async function handleSubmit(event: SubmitEvent) {
    event.preventDefault();
    if (!auth.canManageCatalog) return;
    saving = true;
    error = null;
    feedback = null;

    const lexiconPayload: Record<string, string> = {};
    const activeKeys = new Set<string>();

    for (const row of lexiconRows) {
      const key = row.key.trim();
      if (!key) continue;
      activeKeys.add(key);
      lexiconPayload[key] = row.value.trim();
    }

    // Send empty string for removed keys so backend deletes them from tenant lexicon.
    for (const oldKey of initialLexiconKeys) {
      if (!activeKeys.has(oldKey)) {
        lexiconPayload[oldKey] = "";
      }
    }

    try {
      const updated = await apiRequest<TenantSettingsResponse>("/settings/", {
        method: "PATCH",
        body: {
          privacy_policy_url: privacyPolicyUrl.trim(),
          lead_handoff_minutes: Number(leadHandoffMinutes),
          lexicon: lexiconPayload,
        },
      });
      applySettings(updated);
      feedback = "تنظیمات شرکت با موفقیت ذخیره شد.";
    } catch (err) {
      error = err instanceof ApiError ? err.message : "خطا در ذخیره تنظیمات.";
    } finally {
      saving = false;
    }
  }
</script>

<div class="settings-stack">
  <div class="card">
    <h3>قابلیت‌ها و بلوپرینت‌های فعال (فقط‌خواندنی)</h3>
    <div class="meta-group">
      <div>
        <span class="meta-label">قابلیت‌های فعال:</span>
        <div class="badge-list">
          {#if capabilities.length === 0}
            <span class="muted">موردی فعال نیست</span>
          {:else}
            {#each capabilities as cap (cap)}
              <span class="badge badge-success" dir="ltr">{cap}</span>
            {/each}
          {/if}
        </div>
      </div>

      <div>
        <span class="meta-label">بلوپرینت‌های اعمال‌شده:</span>
        <div class="badge-list">
          {#if blueprints.length === 0}
            <span class="muted">-</span>
          {:else}
            {#each blueprints as bp (bp)}
              <span class="badge" dir="ltr">{bp}</span>
            {/each}
          {/if}
        </div>
      </div>
    </div>
  </div>

  <div class="card">
    <h3>تنظیمات قابل ویرایش شرکت</h3>

    {#if error}
      <div class="alert alert-error">{error}</div>
    {/if}
    {#if feedback}
      <div class="alert alert-success">{feedback}</div>
    {/if}

    {#if loading}
      <p class="muted">در حال بارگذاری تنظیمات...</p>
    {:else}
      <form onsubmit={handleSubmit}>
        <div class="grid-2">
          <div class="field">
            <label for="set-privacy">لینک قوانین حریم خصوصی (DSGVO)</label>
            <input
              id="set-privacy"
              class="input"
              type="url"
              dir="ltr"
              placeholder="https://example.de/datenschutz"
              bind:value={privacyPolicyUrl}
              disabled={!auth.canManageCatalog || saving}
            />
          </div>

          <div class="field">
            <label for="set-handoff">توقف خودکار ربات پس از ثبت سرنخ (دقیقه)</label>
            <input
              id="set-handoff"
              class="input"
              type="number"
              min="0"
              max="10080"
              bind:value={leadHandoffMinutes}
              disabled={!auth.canManageCatalog || saving}
            />
          </div>
        </div>

        <div class="lexicon-box">
          <div class="lexicon-header">
            <h4>واژگان اختصاصی ربات (lexicon)</h4>
            {#if auth.canManageCatalog}
              <button
                type="button"
                class="btn btn-sm"
                onclick={addLexiconRow}
                disabled={saving}
              >
                + افزودن کلید
              </button>
            {/if}
          </div>

          {#if lexiconRows.length === 0}
            <p class="muted">واژه اختصاصی ثبت نشده است (مقادیر پیش‌فرض سیستم استفاده می‌شوند).</p>
          {/if}

          {#each lexiconRows as row (row.id)}
            <div class="lexicon-row">
              <input
                class="input"
                type="text"
                dir="ltr"
                placeholder="کلید (مثلاً more_items_btn)"
                bind:value={row.key}
                disabled={!auth.canManageCatalog || saving}
              />
              <input
                class="input"
                type="text"
                placeholder="متن نمایشی"
                bind:value={row.value}
                disabled={!auth.canManageCatalog || saving}
              />
              {#if auth.canManageCatalog}
                <button
                  type="button"
                  class="btn btn-sm"
                  onclick={() => removeLexiconRow(row.id)}
                  disabled={saving}
                >
                  حذف
                </button>
              {/if}
            </div>
          {/each}
        </div>

        {#if auth.canManageCatalog}
          <div class="form-actions">
            <button type="submit" class="btn btn-primary" disabled={saving}>
              {saving ? "در حال ذخیره..." : "ذخیره تنظیمات"}
            </button>
          </div>
        {/if}
      </form>
    {/if}
  </div>
</div>

<style>
  .settings-stack {
    display: flex;
    flex-direction: column;
    gap: 1rem;
  }

  h3 {
    margin: 0 0 1rem;
    font-size: 1.05rem;
  }

  .meta-group {
    display: flex;
    flex-direction: column;
    gap: 0.85rem;
  }

  .meta-label {
    display: block;
    font-size: 0.85rem;
    color: var(--text-muted);
    margin-bottom: 0.35rem;
  }

  .badge-list {
    display: flex;
    flex-wrap: wrap;
    gap: 0.4rem;
  }

  .grid-2 {
    display: grid;
    grid-template-columns: repeat(2, minmax(0, 1fr));
    gap: 0.75rem;
  }

  .lexicon-box {
    border: 1px solid var(--border);
    border-radius: 8px;
    padding: 0.9rem;
    background: var(--surface-muted);
    margin-top: 0.5rem;
  }

  .lexicon-header {
    display: flex;
    align-items: center;
    justify-content: space-between;
    margin-bottom: 0.7rem;
  }

  .lexicon-header h4 {
    margin: 0;
    font-size: 0.92rem;
  }

  .lexicon-row {
    display: grid;
    grid-template-columns: 1fr 1.6fr auto;
    gap: 0.5rem;
    margin-bottom: 0.5rem;
  }

  .muted {
    margin: 0;
    font-size: 0.85rem;
    color: var(--text-muted);
  }

  .form-actions {
    display: flex;
    justify-content: flex-end;
    margin-top: 1rem;
  }

  @media (max-width: 720px) {
    .grid-2,
    .lexicon-row {
      grid-template-columns: 1fr;
    }
  }
</style>

<!-- File: frontend/src/views/ContactsView.svelte -->
<script lang="ts">
  import { ApiError, apiRequest } from "../lib/api";
  import type { ContactItem, PaginatedResponse } from "../lib/types";

  const PAGE_SIZE = 15;

  const channelLabels: Record<string, string> = {
    whatsapp: "واتسپ",
    telegram: "تلگرام",
    instagram: "اینستاگرام",
  };

  let items = $state<ContactItem[]>([]);
  let totalCount = $state(0);
  let offset = $state(0);
  let loading = $state(false);
  let busyId = $state<number | null>(null);
  let error = $state<string | null>(null);
  let feedback = $state<string | null>(null);

  let searchQuery = $state("");
  let memberFilter = $state("");
  let pausedFilter = $state("");

  const hasPrev = $derived(offset > 0);
  const hasNext = $derived(offset + PAGE_SIZE < totalCount);

  async function loadContacts(targetOffset = offset) {
    loading = true;
    error = null;
    try {
      const data = await apiRequest<PaginatedResponse<ContactItem>>("/contacts/", {
        query: {
          q: searchQuery.trim(),
          is_member: memberFilter,
          paused: pausedFilter,
          limit: PAGE_SIZE,
          offset: targetOffset,
        },
      });
      items = data.results;
      totalCount = data.count;
      offset = data.offset;
    } catch (err) {
      error = err instanceof ApiError ? err.message : "خطا در دریافت لیست مخاطبین.";
    } finally {
      loading = false;
    }
  }

  $effect(() => {
    loadContacts(0);
  });

  function handleSearch(event: SubmitEvent) {
    event.preventDefault();
    loadContacts(0);
  }

  function formatChannels(channels: string[]): string {
    if (!channels || channels.length === 0) return "-";
    return channels.map((ch) => channelLabels[ch] ?? ch).join("، ");
  }

  function formatDateTime(iso: string | null): string {
    if (!iso) return "-";
    const dt = new Date(iso);
    if (Number.isNaN(dt.getTime())) return iso;
    return dt.toLocaleString("fa-IR", {
      dateStyle: "short",
      timeStyle: "short",
    });
  }

  async function triggerHandoff(contact: ContactItem, action: "pause" | "resume") {
    busyId = contact.id;
    error = null;
    feedback = null;
    try {
      const body = action === "pause" ? { action: "pause", minutes: 60 } : { action: "resume" };
      const updated = await apiRequest<ContactItem>(`/contacts/${contact.id}/handoff/`, {
        method: "POST",
        body,
      });
      items = items.map((row) => (row.id === updated.id ? updated : row));
      feedback =
        action === "pause"
          ? `ربات برای «${updated.full_name || `#${updated.id}`}» به مدت ۶۰ دقیقه متوقف شد.`
          : `ربات برای «${updated.full_name || `#${updated.id}`}» مجدداً فعال شد.`;
    } catch (err) {
      error = err instanceof ApiError ? err.message : "خطا در تغییر وضعیت ربات مخاطب.";
    } finally {
      busyId = null;
    }
  }
</script>

<div class="card">
  <div class="toolbar">
    <form class="filters" onsubmit={handleSearch}>
      <input
        class="input"
        type="text"
        placeholder="جستجو بر اساس نام، موبایل یا ایمیل..."
        bind:value={searchQuery}
      />
      <select class="select" bind:value={memberFilter} onchange={() => loadContacts(0)}>
        <option value="">همه کاربران</option>
        <option value="true">اعضای تاییدشده</option>
        <option value="false">کاربران مهمان</option>
      </select>
      <select class="select" bind:value={pausedFilter} onchange={() => loadContacts(0)}>
        <option value="">همه وضعیت‌های ربات</option>
        <option value="true">متوقف (پاسخگویی مشاور)</option>
        <option value="false">ربات فعال</option>
      </select>
      <button type="submit" class="btn" disabled={loading}>جستجو</button>
    </form>
  </div>

  {#if error}
    <div class="alert alert-error">{error}</div>
  {/if}
  {#if feedback}
    <div class="alert alert-success">{feedback}</div>
  {/if}

  {#if loading}
    <p class="state-msg">در حال بارگذاری مخاطبین...</p>
  {:else if items.length === 0}
    <p class="state-msg">مخاطبی با این فیلترها یافت نشد.</p>
  {:else}
    <div class="table-wrap">
      <table>
        <thead>
          <tr>
            <th>#</th>
            <th>نام و اطلاعات تماس</th>
            <th>عضویت</th>
            <th>کانال‌های متصل</th>
            <th>وضعیت ربات</th>
            <th>توقف تا</th>
            <th>عملیات مشاور</th>
          </tr>
        </thead>
        <tbody>
          {#each items as contact (contact.id)}
            <tr>
              <td>{contact.id}</td>
              <td>
                <div class="title-cell">{contact.full_name || `مخاطب #${contact.id}`}</div>
                {#if contact.phone}
                  <div class="sub-cell" dir="ltr">{contact.phone}</div>
                {/if}
                {#if contact.email}
                  <div class="sub-cell" dir="ltr">{contact.email}</div>
                {/if}
              </td>
              <td>
                <span class={["badge", contact.is_member ? "badge-success" : ""]}>
                  {contact.is_member ? "عضو" : "مهمان"}
                </span>
              </td>
              <td>{formatChannels(contact.connected_channels)}</td>
              <td>
                <span class={["badge", contact.is_bot_paused ? "badge-warning" : "badge-success"]}>
                  {contact.is_bot_paused ? "متوقف (مشاور)" : "ربات فعال"}
                </span>
              </td>
              <td>{contact.is_bot_paused ? formatDateTime(contact.bot_paused_until) : "-"}</td>
              <td class="actions-cell">
                {#if contact.is_bot_paused}
                  <button
                    type="button"
                    class="btn btn-sm btn-primary"
                    disabled={busyId === contact.id}
                    onclick={() => triggerHandoff(contact, "resume")}
                  >
                    فعال‌سازی مجدد ربات
                  </button>
                {:else}
                  <button
                    type="button"
                    class="btn btn-sm"
                    disabled={busyId === contact.id}
                    onclick={() => triggerHandoff(contact, "pause")}
                  >
                    توقف ربات (۶۰ دقیقه)
                  </button>
                {/if}
              </td>
            </tr>
          {/each}
        </tbody>
      </table>
    </div>

    <div class="pagination">
      <span>مجموع: {totalCount} مخاطب</span>
      <div class="page-btns">
        <button
          type="button"
          class="btn btn-sm"
          disabled={!hasPrev || loading}
          onclick={() => loadContacts(Math.max(0, offset - PAGE_SIZE))}
        >
          صفحه قبل
        </button>
        <button
          type="button"
          class="btn btn-sm"
          disabled={!hasNext || loading}
          onclick={() => loadContacts(offset + PAGE_SIZE)}
        >
          صفحه بعد
        </button>
      </div>
    </div>
  {/if}
</div>

<style>
  .toolbar {
    margin-bottom: 1rem;
  }

  .filters {
    display: flex;
    flex-wrap: wrap;
    gap: 0.5rem;
  }

  .filters .input,
  .filters .select {
    width: auto;
    min-width: 170px;
    flex: 1;
  }

  .table-wrap {
    overflow-x: auto;
  }

  table {
    width: 100%;
    border-collapse: collapse;
    font-size: 0.88rem;
  }

  th,
  td {
    text-align: right;
    padding: 0.65rem 0.6rem;
    border-bottom: 1px solid var(--border);
    vertical-align: middle;
  }

  th {
    background: var(--surface-muted);
    color: var(--text-muted);
    font-weight: 600;
  }

  .title-cell {
    font-weight: 600;
  }

  .sub-cell {
    font-size: 0.78rem;
    color: var(--text-muted);
  }

  .actions-cell {
    white-space: nowrap;
  }

  .state-msg {
    color: var(--text-muted);
    text-align: center;
    padding: 1.5rem 0;
  }

  .pagination {
    display: flex;
    align-items: center;
    justify-content: space-between;
    margin-top: 1rem;
    font-size: 0.86rem;
    color: var(--text-muted);
  }

  .page-btns {
    display: flex;
    gap: 0.5rem;
  }
</style>

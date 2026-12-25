<!-- File: frontend/src/views/InteractionsView.svelte -->
<script lang="ts">
  import { ApiError, apiRequest } from "../lib/api";
  import type { InteractionItem, PaginatedResponse } from "../lib/types";

  const PAGE_SIZE = 15;

  const kindLabels: Record<InteractionItem["kind"], string> = {
    lead: "سرنخ (مشاوره)",
    booking: "رزرو نوبت",
    favorite: "علاقه‌مندی",
    order: "سفارش",
  };

  const statusLabels: Record<InteractionItem["status"], string> = {
    active: "فعال",
    pending: "در انتظار",
    confirmed: "تاییدشده",
    completed: "تکمیل‌شده",
    cancelled: "لغوشده",
  };

  let items = $state<InteractionItem[]>([]);
  let totalCount = $state(0);
  let offset = $state(0);
  let loading = $state(false);
  let busyId = $state<number | null>(null);
  let error = $state<string | null>(null);
  let feedback = $state<string | null>(null);

  let kindFilter = $state("");
  let statusFilter = $state("");

  let noteTarget = $state<InteractionItem | null>(null);
  let noteText = $state("");
  let noteSaving = $state(false);
  let noteError = $state<string | null>(null);

  const hasPrev = $derived(offset > 0);
  const hasNext = $derived(offset + PAGE_SIZE < totalCount);

  async function loadInteractions(targetOffset = offset) {
    loading = true;
    error = null;
    try {
      const data = await apiRequest<PaginatedResponse<InteractionItem>>("/interactions/", {
        query: {
          kind: kindFilter,
          status: statusFilter,
          limit: PAGE_SIZE,
          offset: targetOffset,
        },
      });
      items = data.results;
      totalCount = data.count;
      offset = data.offset;
    } catch (err) {
      error = err instanceof ApiError ? err.message : "خطا در دریافت لیست تعاملات.";
    } finally {
      loading = false;
    }
  }

  $effect(() => {
    loadInteractions(0);
  });

  function statusBadgeClass(statusVal: InteractionItem["status"]): string {
    if (statusVal === "confirmed" || statusVal === "completed" || statusVal === "active") {
      return "badge-success";
    }
    if (statusVal === "pending") {
      return "badge-warning";
    }
    return "badge-danger";
  }

  function formatFiltersSnapshot(payload: Record<string, unknown>): string {
    const filters = payload?.active_filters;
    if (!filters || typeof filters !== "object" || Array.isArray(filters)) {
      return "-";
    }
    const entries = Object.entries(filters as Record<string, unknown>);
    if (entries.length === 0) return "-";
    return entries.map(([k, v]) => `${k}: ${String(v)}`).join(" | ");
  }

  function getStaffNote(payload: Record<string, unknown>): string {
    return typeof payload?.staff_note === "string" ? payload.staff_note : "";
  }

  async function updateStatus(item: InteractionItem, newStatus: InteractionItem["status"]) {
    busyId = item.id;
    error = null;
    feedback = null;
    try {
      const updated = await apiRequest<InteractionItem>(`/interactions/${item.id}/`, {
        method: "PATCH",
        body: { status: newStatus },
      });
      items = items.map((row) => (row.id === updated.id ? updated : row));
      feedback = `وضعیت تعامل #${updated.id} به «${statusLabels[updated.status]}» تغییر یافت.`;
    } catch (err) {
      if (err instanceof ApiError && err.status === 409) {
        error =
          "تداخل زمانی (409): این بازه نوبت هم‌اکنون توسط رزرو فعال دیگری اشغال شده است و قابل تایید مجدد نیست.";
      } else {
        error = err instanceof ApiError ? err.message : "خطا در تغییر وضعیت تعامل.";
      }
    } finally {
      busyId = null;
    }
  }

  function openNoteModal(item: InteractionItem) {
    noteTarget = item;
    noteText = getStaffNote(item.payload);
    noteError = null;
  }

  function closeNoteModal() {
    noteTarget = null;
    noteError = null;
  }

  async function saveNote(event: SubmitEvent) {
    event.preventDefault();
    if (!noteTarget) return;
    noteSaving = true;
    noteError = null;
    try {
      const updated = await apiRequest<InteractionItem>(`/interactions/${noteTarget.id}/`, {
        method: "PATCH",
        body: { staff_note: noteText.trim() },
      });
      items = items.map((row) => (row.id === updated.id ? updated : row));
      feedback = `یادداشت کارشناس برای تعامل #${updated.id} ذخیره شد.`;
      closeNoteModal();
    } catch (err) {
      noteError = err instanceof ApiError ? err.message : "خطا در ذخیره یادداشت.";
    } finally {
      noteSaving = false;
    }
  }
</script>

<div class="card">
  <div class="toolbar">
    <div class="filters">
      <select class="select" bind:value={kindFilter} onchange={() => loadInteractions(0)}>
        <option value="">همه انواع تعامل</option>
        <option value="lead">سرنخ (مشاوره)</option>
        <option value="booking">رزرو نوبت</option>
        <option value="favorite">علاقه‌مندی</option>
        <option value="order">سفارش</option>
      </select>

      <select class="select" bind:value={statusFilter} onchange={() => loadInteractions(0)}>
        <option value="">همه وضعیت‌ها</option>
        <option value="pending">در انتظار</option>
        <option value="confirmed">تاییدشده</option>
        <option value="completed">تکمیل‌شده</option>
        <option value="cancelled">لغوشده</option>
        <option value="active">فعال</option>
      </select>
    </div>

    <button type="button" class="btn" onclick={() => loadInteractions(offset)} disabled={loading}>
      به‌روزرسانی
    </button>
  </div>

  {#if error}
    <div class="alert alert-error">{error}</div>
  {/if}
  {#if feedback}
    <div class="alert alert-success">{feedback}</div>
  {/if}

  {#if loading}
    <p class="state-msg">در حال بارگذاری تعاملات...</p>
  {:else if items.length === 0}
    <p class="state-msg">تعاملی با این فیلترها یافت نشد.</p>
  {:else}
    <div class="table-wrap">
      <table>
        <thead>
          <tr>
            <th>#</th>
            <th>نوع</th>
            <th>مخاطب</th>
            <th>مورد مرتبط</th>
            <th>زمان نوبت / فیلترها</th>
            <th>یادداشت کارشناس</th>
            <th>وضعیت</th>
            <th>عملیات</th>
          </tr>
        </thead>
        <tbody>
          {#each items as item (item.id)}
            <tr>
              <td>{item.id}</td>
              <td>{kindLabels[item.kind] ?? item.kind}</td>
              <td>
                <div class="title-cell">
                  {item.contact.full_name || `مخاطب #${item.contact.id}`}
                </div>
                {#if item.contact.phone || item.contact.email}
                  <div class="sub-cell" dir="ltr">
                    {item.contact.phone || item.contact.email}
                  </div>
                {/if}
              </td>
              <td>{item.offering?.title ?? "-"}</td>
              <td>
                {#if item.formatted_slot}
                  <div class="slot-text">{item.formatted_slot}</div>
                {:else}
                  <div class="sub-cell">{formatFiltersSnapshot(item.payload)}</div>
                {/if}
              </td>
              <td>
                <div class="note-preview">{getStaffNote(item.payload) || "-"}</div>
              </td>
              <td>
                <span class={["badge", statusBadgeClass(item.status)]}>
                  {statusLabels[item.status] ?? item.status}
                </span>
              </td>
              <td class="actions-cell">
                {#if item.kind !== "favorite"}
                  {#if item.kind === "booking" && item.status !== "confirmed"}
                    <button
                      type="button"
                      class="btn btn-sm btn-primary"
                      disabled={busyId === item.id}
                      onclick={() => updateStatus(item, "confirmed")}
                    >
                      تایید
                    </button>
                  {/if}
                  {#if item.status !== "completed"}
                    <button
                      type="button"
                      class="btn btn-sm"
                      disabled={busyId === item.id}
                      onclick={() => updateStatus(item, "completed")}
                    >
                      تکمیل
                    </button>
                  {/if}
                  {#if item.status !== "cancelled"}
                    <button
                      type="button"
                      class="btn btn-sm btn-danger"
                      disabled={busyId === item.id}
                      onclick={() => updateStatus(item, "cancelled")}
                    >
                      لغو
                    </button>
                  {/if}
                {/if}
                <button
                  type="button"
                  class="btn btn-sm"
                  disabled={busyId === item.id}
                  onclick={() => openNoteModal(item)}
                >
                  یادداشت
                </button>
              </td>
            </tr>
          {/each}
        </tbody>
      </table>
    </div>

    <div class="pagination">
      <span>مجموع: {totalCount} مورد</span>
      <div class="page-btns">
        <button
          type="button"
          class="btn btn-sm"
          disabled={!hasPrev || loading}
          onclick={() => loadInteractions(Math.max(0, offset - PAGE_SIZE))}
        >
          صفحه قبل
        </button>
        <button
          type="button"
          class="btn btn-sm"
          disabled={!hasNext || loading}
          onclick={() => loadInteractions(offset + PAGE_SIZE)}
        >
          صفحه بعد
        </button>
      </div>
    </div>
  {/if}
</div>

{#if noteTarget}
  <div class="modal-backdrop" role="dialog" aria-modal="true">
    <div class="card modal-card">
      <div class="modal-header">
        <h3>یادداشت کارشناس — تعامل #{noteTarget.id}</h3>
        <button type="button" class="btn btn-sm" onclick={closeNoteModal} disabled={noteSaving}>
          بستن
        </button>
      </div>

      {#if noteError}
        <div class="alert alert-error">{noteError}</div>
      {/if}

      <form onsubmit={saveNote}>
        <div class="field">
          <label for="staff-note">متن یادداشت (برای حذف، فیلد را خالی بگذارید)</label>
          <textarea
            id="staff-note"
            class="textarea"
            rows="4"
            maxlength="2000"
            bind:value={noteText}
          ></textarea>
        </div>

        <div class="modal-actions">
          <button type="button" class="btn" onclick={closeNoteModal} disabled={noteSaving}>
            انصراف
          </button>
          <button type="submit" class="btn btn-primary" disabled={noteSaving}>
            {noteSaving ? "در حال ذخیره..." : "ذخیره یادداشت"}
          </button>
        </div>
      </form>
    </div>
  </div>
{/if}

<style>
  .toolbar {
    display: flex;
    align-items: center;
    justify-content: space-between;
    gap: 0.75rem;
    margin-bottom: 1rem;
    flex-wrap: wrap;
  }

  .filters {
    display: flex;
    gap: 0.5rem;
    flex-wrap: wrap;
  }

  .filters .select {
    width: auto;
    min-width: 165px;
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

  .slot-text {
    font-size: 0.83rem;
    font-weight: 500;
  }

  .note-preview {
    max-width: 200px;
    font-size: 0.82rem;
    color: var(--text-muted);
    overflow: hidden;
    text-overflow: ellipsis;
    white-space: nowrap;
  }

  .actions-cell {
    display: flex;
    gap: 0.35rem;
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

  .modal-backdrop {
    position: fixed;
    inset: 0;
    background: rgba(15, 23, 42, 0.55);
    display: flex;
    align-items: center;
    justify-content: center;
    padding: 1rem;
    z-index: 50;
  }

  .modal-card {
    width: 100%;
    max-width: 520px;
  }

  .modal-header {
    display: flex;
    align-items: center;
    justify-content: space-between;
    margin-bottom: 1rem;
  }

  .modal-header h3 {
    margin: 0;
    font-size: 1.05rem;
  }

  .modal-actions {
    display: flex;
    justify-content: flex-end;
    gap: 0.6rem;
    margin-top: 1rem;
  }
</style>

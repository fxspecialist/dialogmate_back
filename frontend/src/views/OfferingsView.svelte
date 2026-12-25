<!-- File: frontend/src/views/OfferingsView.svelte -->
<script lang="ts">
  import OfferingModal from "../components/OfferingModal.svelte";
  import { ApiError, apiRequest } from "../lib/api";
  import { auth } from "../lib/auth.svelte";
  import type { Offering, PaginatedResponse } from "../lib/types";

  const PAGE_SIZE = 15;

  const statusLabels: Record<Offering["status"], string> = {
    active: "فعال",
    draft: "پیش‌نویس",
    reserved: "رزروشده",
    archived: "آرشیو",
  };

  const modeLabels: Record<Offering["fulfillment_mode"], string> = {
    lead: "سرنخ",
    booking: "رزرو نوبت",
    order: "سفارش",
  };

  let items = $state<Offering[]>([]);
  let totalCount = $state(0);
  let offset = $state(0);
  let loading = $state(false);
  let error = $state<string | null>(null);
  let feedback = $state<string | null>(null);

  let searchQuery = $state("");
  let categoryFilter = $state("");
  let statusFilter = $state("");
  let modeFilter = $state("");

  let modalOpen = $state(false);
  let editingOffering = $state<Offering | null>(null);

  const hasPrev = $derived(offset > 0);
  const hasNext = $derived(offset + PAGE_SIZE < totalCount);

  async function loadOfferings(targetOffset = offset) {
    loading = true;
    error = null;
    try {
      const data = await apiRequest<PaginatedResponse<Offering>>("/offerings/", {
        query: {
          q: searchQuery.trim(),
          category_slug: categoryFilter.trim(),
          status: statusFilter,
          fulfillment_mode: modeFilter,
          limit: PAGE_SIZE,
          offset: targetOffset,
        },
      });
      items = data.results;
      totalCount = data.count;
      offset = data.offset;
    } catch (err) {
      error = err instanceof ApiError ? err.message : "خطا در دریافت لیست کاتالوگ.";
    } finally {
      loading = false;
    }
  }

  $effect(() => {
    loadOfferings(0);
  });

  function handleFilterSubmit(event: SubmitEvent) {
    event.preventDefault();
    loadOfferings(0);
  }

  function openCreate() {
    editingOffering = null;
    modalOpen = true;
  }

  function openEdit(item: Offering) {
    editingOffering = item;
    modalOpen = true;
  }

  function closeModal() {
    modalOpen = false;
    editingOffering = null;
  }

  function handleSaved(saved: Offering) {
    closeModal();
    feedback = `«${saved.title}» با موفقیت ذخیره شد.`;
    loadOfferings(offset);
  }

  async function handleDelete(item: Offering) {
    if (!confirm(`آیا از حذف «${item.title}» مطمئن هستید؟`)) {
      return;
    }
    error = null;
    feedback = null;
    try {
      await apiRequest<void>(`/offerings/${item.id}/`, { method: "DELETE" });
      feedback = `«${item.title}» حذف شد.`;
      const nextOffset = items.length === 1 && offset > 0 ? Math.max(0, offset - PAGE_SIZE) : offset;
      await loadOfferings(nextOffset);
    } catch (err) {
      error = err instanceof ApiError ? err.message : "خطا در حذف مورد.";
    }
  }

  function summarizeAttrs(attrs: Record<string, unknown>): string {
    const parts: string[] = [];
    if (attrs.city) parts.push(String(attrs.city));
    if (attrs.rooms !== undefined && attrs.rooms !== "") parts.push(`${attrs.rooms} اتاق`);
    if (attrs.area_sqm !== undefined && attrs.area_sqm !== "") parts.push(`${attrs.area_sqm} متر`);
    if (attrs.duration_min !== undefined && attrs.duration_min !== "") {
      parts.push(`${attrs.duration_min} دقیقه`);
    }
    return parts.length > 0 ? parts.join(" • ") : "-";
  }

  function statusBadgeClass(statusVal: Offering["status"]): string {
    if (statusVal === "active") return "badge-success";
    if (statusVal === "reserved" || statusVal === "draft") return "badge-warning";
    return "badge-danger";
  }
</script>

<div class="card">
  <div class="toolbar">
    <form class="filters" onsubmit={handleFilterSubmit}>
      <input
        class="input"
        type="text"
        placeholder="جستجو در عنوان یا توضیحات..."
        bind:value={searchQuery}
      />
      <input
        class="input"
        type="text"
        dir="ltr"
        placeholder="category_slug"
        bind:value={categoryFilter}
      />
      <select class="select" bind:value={statusFilter}>
        <option value="">همه وضعیت‌ها</option>
        <option value="active">فعال</option>
        <option value="draft">پیش‌نویس</option>
        <option value="reserved">رزروشده</option>
        <option value="archived">آرشیو</option>
      </select>
      <select class="select" bind:value={modeFilter}>
        <option value="">همه انواع ارائه</option>
        <option value="lead">سرنخ</option>
        <option value="booking">رزرو نوبت</option>
        <option value="order">سفارش</option>
      </select>
      <button type="submit" class="btn" disabled={loading}>اعمال فیلتر</button>
    </form>

    {#if auth.canManageCatalog}
      <button type="button" class="btn btn-primary" onclick={openCreate}>
        + افزودن مورد جدید
      </button>
    {/if}
  </div>

  {#if error}
    <div class="alert alert-error">{error}</div>
  {/if}
  {#if feedback}
    <div class="alert alert-success">{feedback}</div>
  {/if}

  {#if loading}
    <p class="state-msg">در حال بارگذاری کاتالوگ...</p>
  {:else if items.length === 0}
    <p class="state-msg">موردی با این فیلترها یافت نشد.</p>
  {:else}
    <div class="table-wrap">
      <table>
        <thead>
          <tr>
            <th>#</th>
            <th>عنوان</th>
            <th>دسته‌بندی</th>
            <th>قیمت</th>
            <th>ویژگی‌ها</th>
            <th>نوع</th>
            <th>وضعیت</th>
            {#if auth.canManageCatalog}
              <th>عملیات</th>
            {/if}
          </tr>
        </thead>
        <tbody>
          {#each items as item (item.id)}
            <tr>
              <td>{item.id}</td>
              <td>
                <div class="title-cell">{item.title}</div>
                {#if item.summary}
                  <div class="sub-cell">{item.summary}</div>
                {/if}
              </td>
              <td dir="ltr">{item.category_slug}</td>
              <td>{item.formatted_price}</td>
              <td>{summarizeAttrs(item.attributes)}</td>
              <td>{modeLabels[item.fulfillment_mode] ?? item.fulfillment_mode}</td>
              <td>
                <span class={["badge", statusBadgeClass(item.status)]}>
                  {statusLabels[item.status] ?? item.status}
                </span>
              </td>
              {#if auth.canManageCatalog}
                <td class="actions-cell">
                  <button type="button" class="btn btn-sm" onclick={() => openEdit(item)}>
                    ویرایش
                  </button>
                  <button
                    type="button"
                    class="btn btn-sm btn-danger"
                    onclick={() => handleDelete(item)}
                  >
                    حذف
                  </button>
                </td>
              {/if}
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
          onclick={() => loadOfferings(Math.max(0, offset - PAGE_SIZE))}
        >
          صفحه قبل
        </button>
        <button
          type="button"
          class="btn btn-sm"
          disabled={!hasNext || loading}
          onclick={() => loadOfferings(offset + PAGE_SIZE)}
        >
          صفحه بعد
        </button>
      </div>
    </div>
  {/if}
</div>

{#if modalOpen}
  <OfferingModal offering={editingOffering} onClose={closeModal} onSaved={handleSaved} />
{/if}

<style>
  .toolbar {
    display: flex;
    flex-wrap: wrap;
    align-items: center;
    justify-content: space-between;
    gap: 0.75rem;
    margin-bottom: 1rem;
  }

  .filters {
    display: flex;
    flex-wrap: wrap;
    gap: 0.5rem;
    flex: 1;
  }

  .filters .input,
  .filters .select {
    width: auto;
    min-width: 150px;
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
    display: flex;
    gap: 0.4rem;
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

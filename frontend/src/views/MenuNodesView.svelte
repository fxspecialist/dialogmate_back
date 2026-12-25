<!-- File: frontend/src/views/MenuNodesView.svelte -->
<script lang="ts">
  import { ApiError, apiRequest } from "../lib/api";
  import { auth } from "../lib/auth.svelte";
  import type { MenuNodeItem } from "../lib/types";

  interface MenuNodesResponse {
    count: number;
    results: MenuNodeItem[];
  }

  const nodeTypeLabels: Record<MenuNodeItem["node_type"], string> = {
    menu: "منو",
    catalog: "کاتالوگ",
    help: "راهنما",
    favorites: "علاقه‌مندی‌ها",
    auth: "ورود اعضا",
  };

  let nodes = $state<MenuNodeItem[]>([]);
  let loading = $state(false);
  let error = $state<string | null>(null);
  let feedback = $state<string | null>(null);
  let busyNodeId = $state<number | null>(null);

  let typeFilter = $state("");
  let activeFilter = $state("");

  let editingNode = $state<MenuNodeItem | null>(null);
  let editTitle = $state("");
  let editBody = $state("");
  let editSortOrder = $state(0);
  let editIsActive = $state(true);
  let editConfigJson = $state("{}");
  let modalSaving = $state(false);
  let modalError = $state<string | null>(null);

  async function loadNodes() {
    loading = true;
    error = null;
    try {
      const data = await apiRequest<MenuNodesResponse>("/menu-nodes/", {
        query: {
          node_type: typeFilter,
          is_active: activeFilter,
        },
      });
      nodes = data.results;
    } catch (err) {
      error = err instanceof ApiError ? err.message : "خطا در دریافت ساختار منوها.";
    } finally {
      loading = false;
    }
  }

  $effect(() => {
    loadNodes();
  });

  async function toggleActive(node: MenuNodeItem) {
    if (!auth.canManageCatalog) return;
    busyNodeId = node.id;
    error = null;
    feedback = null;
    try {
      const updated = await apiRequest<MenuNodeItem>(`/menu-nodes/${node.id}/`, {
        method: "PATCH",
        body: { is_active: !node.is_active },
      });
      nodes = nodes.map((item) => (item.id === updated.id ? updated : item));
      feedback = `وضعیت گره «${updated.title}» به‌روزرسانی شد.`;
    } catch (err) {
      error = err instanceof ApiError ? err.message : "خطا در تغییر وضعیت گره.";
    } finally {
      busyNodeId = null;
    }
  }

  function openEdit(node: MenuNodeItem) {
    editingNode = node;
    editTitle = node.title;
    editBody = node.body;
    editSortOrder = node.sort_order;
    editIsActive = node.is_active;
    editConfigJson = JSON.stringify(node.config ?? {}, null, 2);
    modalError = null;
  }

  function closeEdit() {
    editingNode = null;
    modalError = null;
  }

  async function saveEdit(event: SubmitEvent) {
    event.preventDefault();
    if (!editingNode) return;
    modalError = null;

    let parsedConfig: Record<string, unknown>;
    try {
      const parsed = JSON.parse(editConfigJson || "{}");
      if (!parsed || typeof parsed !== "object" || Array.isArray(parsed)) {
        modalError = "فیلد config باید یک آبجکت JSON معتبر باشد.";
        return;
      }
      parsedConfig = parsed as Record<string, unknown>;
    } catch {
      modalError = "فرمت JSON در فیلد config معتبر نیست.";
      return;
    }

    modalSaving = true;
    try {
      const updated = await apiRequest<MenuNodeItem>(`/menu-nodes/${editingNode.id}/`, {
        method: "PATCH",
        body: {
          title: editTitle.trim(),
          body: editBody,
          sort_order: Number(editSortOrder),
          is_active: editIsActive,
          config: parsedConfig,
        },
      });
      nodes = nodes.map((item) => (item.id === updated.id ? updated : item));
      feedback = `گره «${updated.title}» با موفقیت ذخیره شد.`;
      closeEdit();
    } catch (err) {
      modalError = err instanceof ApiError ? err.message : "خطا در ذخیره گره منو.";
    } finally {
      modalSaving = false;
    }
  }
</script>

<div class="card">
  <div class="toolbar">
    <div class="filters">
      <select class="select" bind:value={typeFilter} onchange={loadNodes}>
        <option value="">همه انواع گره</option>
        <option value="menu">منو</option>
        <option value="catalog">کاتالوگ</option>
        <option value="help">راهنما</option>
        <option value="favorites">علاقه‌مندی‌ها</option>
        <option value="auth">ورود اعضا</option>
      </select>

      <select class="select" bind:value={activeFilter} onchange={loadNodes}>
        <option value="">همه وضعیت‌ها</option>
        <option value="true">فعال</option>
        <option value="false">غیرفعال</option>
      </select>
    </div>

    <button type="button" class="btn" onclick={loadNodes} disabled={loading}>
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
    <p class="state-msg">در حال بارگذاری ساختار منو...</p>
  {:else if nodes.length === 0}
    <p class="state-msg">گره‌ای یافت نشد.</p>
  {:else}
    <div class="table-wrap">
      <table>
        <thead>
          <tr>
            <th>کد گره</th>
            <th>عنوان</th>
            <th>والد</th>
            <th>نوع</th>
            <th>قابلیت مورد نیاز</th>
            <th>ترتیب</th>
            <th>وضعیت</th>
            {#if auth.canManageCatalog}
              <th>عملیات</th>
            {/if}
          </tr>
        </thead>
        <tbody>
          {#each nodes as node (node.id)}
            <tr>
              <td dir="ltr"><code>{node.code}</code></td>
              <td>{node.title}</td>
              <td dir="ltr">{node.parent_code ?? "-"}</td>
              <td>{nodeTypeLabels[node.node_type] ?? node.node_type}</td>
              <td dir="ltr">{node.required_capability || "-"}</td>
              <td>{node.sort_order}</td>
              <td>
                <span class={["badge", node.is_active ? "badge-success" : "badge-danger"]}>
                  {node.is_active ? "فعال" : "غیرفعال"}
                </span>
              </td>
              {#if auth.canManageCatalog}
                <td class="actions-cell">
                  <button
                    type="button"
                    class="btn btn-sm"
                    disabled={busyNodeId === node.id}
                    onclick={() => toggleActive(node)}
                  >
                    {node.is_active ? "غیرفعال" : "فعال"}
                  </button>
                  <button type="button" class="btn btn-sm" onclick={() => openEdit(node)}>
                    ویرایش
                  </button>
                </td>
              {/if}
            </tr>
          {/each}
        </tbody>
      </table>
    </div>
  {/if}
</div>

{#if editingNode}
  <div class="modal-backdrop" role="dialog" aria-modal="true">
    <div class="card modal-card">
      <div class="modal-header">
        <h3>ویرایش گره: {editingNode.code}</h3>
        <button type="button" class="btn btn-sm" onclick={closeEdit} disabled={modalSaving}>
          بستن
        </button>
      </div>

      {#if modalError}
        <div class="alert alert-error">{modalError}</div>
      {/if}

      <form onsubmit={saveEdit}>
        <div class="grid-2">
          <div class="field">
            <label for="mn-title">عنوان *</label>
            <input id="mn-title" class="input" type="text" bind:value={editTitle} required />
          </div>

          <div class="field">
            <label for="mn-sort">ترتیب نمایش (sort_order)</label>
            <input
              id="mn-sort"
              class="input"
              type="number"
              min="0"
              max="32767"
              bind:value={editSortOrder}
            />
          </div>
        </div>

        <div class="field">
          <label for="mn-body">متن پیام گره</label>
          <textarea id="mn-body" class="textarea" rows="3" bind:value={editBody}></textarea>
        </div>

        <div class="field checkbox-field">
          <label>
            <input type="checkbox" bind:checked={editIsActive} />
            گره فعال باشد
          </label>
        </div>

        <div class="field">
          <label for="mn-config">پیکربندی JSON (config)</label>
          <textarea
            id="mn-config"
            class="textarea"
            dir="ltr"
            rows="6"
            bind:value={editConfigJson}
          ></textarea>
        </div>

        <div class="modal-actions">
          <button type="button" class="btn" onclick={closeEdit} disabled={modalSaving}>
            انصراف
          </button>
          <button type="submit" class="btn btn-primary" disabled={modalSaving}>
            {modalSaving ? "در حال ذخیره..." : "ذخیره تغییرات"}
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
    min-width: 160px;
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
    max-width: 680px;
    max-height: 92vh;
    overflow-y: auto;
  }

  .modal-header {
    display: flex;
    align-items: center;
    justify-content: space-between;
    margin-bottom: 1rem;
  }

  .modal-header h3 {
    margin: 0;
    font-size: 1.1rem;
  }

  .grid-2 {
    display: grid;
    grid-template-columns: repeat(2, minmax(0, 1fr));
    gap: 0.75rem;
  }

  .checkbox-field label {
    display: inline-flex;
    align-items: center;
    gap: 0.45rem;
    font-weight: 500;
  }

  .modal-actions {
    display: flex;
    justify-content: flex-end;
    gap: 0.6rem;
    margin-top: 1rem;
  }
</style>

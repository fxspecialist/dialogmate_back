<!-- File: frontend/src/components/OfferingModal.svelte -->
<script lang="ts">
  import { ApiError, apiRequest } from "../lib/api";
  import type { Offering, OfferingMediaItem } from "../lib/types";

  interface Props {
    offering: Offering | null;
    onClose: () => void;
    onSaved: (saved: Offering) => void;
  }

  interface AttrRow {
    id: number;
    key: string;
    value: string;
  }

  interface MediaRow {
    id: number;
    type: "image" | "document" | "video";
    url: string;
    caption: string;
  }

  let { offering, onClose, onSaved }: Props = $props();

  let rowSeq = 1;
  const nextRowId = () => rowSeq++;

  function buildInitialAttrs(source: Offering | null): AttrRow[] {
    const attrs = source?.attributes ?? {};
    const entries = Object.entries(attrs);
    if (entries.length === 0) {
      return [
        { id: nextRowId(), key: "city", value: "" },
        { id: nextRowId(), key: "rooms", value: "" },
        { id: nextRowId(), key: "area_sqm", value: "" },
      ];
    }
    return entries.map(([key, value]) => ({
      id: nextRowId(),
      key,
      value:
        value === null || value === undefined
          ? ""
          : typeof value === "object"
            ? JSON.stringify(value)
            : String(value),
    }));
  }

  function buildInitialMedia(source: Offering | null): MediaRow[] {
    const items = source?.media ?? [];
    return items.map((item) => ({
      id: nextRowId(),
      type: item.type ?? "image",
      url: item.url ?? "",
      caption: item.caption ?? "",
    }));
  }

  let categorySlug = $state("re_invest_apt");
  let title = $state("");
  let summary = $state("");
  let description = $state("");
  let basePrice = $state("");
  let pricingModel = $state<Offering["pricing_model"]>("fixed");
  let currency = $state("EUR");
  let fulfillmentMode = $state<Offering["fulfillment_mode"]>("lead");
  let status = $state<Offering["status"]>("active");
  let attrRows = $state<AttrRow[]>([]);
  let mediaRows = $state<MediaRow[]>([]);

  $effect(() => {
    categorySlug = offering?.category_slug ?? "re_invest_apt";
    title = offering?.title ?? "";
    summary = offering?.summary ?? "";
    description = offering?.description ?? "";
    basePrice = offering?.base_price ?? "";
    pricingModel = offering?.pricing_model ?? "fixed";
    currency = offering?.currency ?? "EUR";
    fulfillmentMode = offering?.fulfillment_mode ?? "lead";
    status = offering?.status ?? "active";
    attrRows = buildInitialAttrs(offering);
    mediaRows = buildInitialMedia(offering);
  });

  let saving = $state(false);
  let error = $state<string | null>(null);

  const isEdit = $derived(offering !== null);

  function addAttrRow() {
    attrRows = [...attrRows, { id: nextRowId(), key: "", value: "" }];
  }

  function removeAttrRow(id: number) {
    attrRows = attrRows.filter((row) => row.id !== id);
  }

  function addMediaRow() {
    mediaRows = [...mediaRows, { id: nextRowId(), type: "image", url: "", caption: "" }];
  }

  function removeMediaRow(id: number) {
    mediaRows = mediaRows.filter((row) => row.id !== id);
  }

  function parseAttrValue(raw: string): unknown {
    const trimmed = raw.trim();
    if (trimmed === "true") return true;
    if (trimmed === "false") return false;
    if (/^-?\d+(\.\d+)?$/.test(trimmed)) {
      const num = Number(trimmed);
      if (Number.isFinite(num)) return num;
    }
    if (
      (trimmed.startsWith("{") && trimmed.endsWith("}")) ||
      (trimmed.startsWith("[") && trimmed.endsWith("]"))
    ) {
      try {
        return JSON.parse(trimmed);
      } catch {
        return trimmed;
      }
    }
    return trimmed;
  }

  async function handleSubmit(event: SubmitEvent) {
    event.preventDefault();
    error = null;

    const cleanSlug = categorySlug.trim();
    const cleanTitle = title.trim();
    if (!cleanSlug || !cleanTitle) {
      error = "عنوان و اسلاگ دسته‌بندی الزامی هستند.";
      return;
    }

    const attributes: Record<string, unknown> = {};
    for (const row of attrRows) {
      const key = row.key.trim();
      const val = row.value.trim();
      if (!key || !val) continue;
      attributes[key] = parseAttrValue(val);
    }

    const media: OfferingMediaItem[] = [];
    for (const row of mediaRows) {
      const url = row.url.trim();
      if (!url) continue;
      const item: OfferingMediaItem = { type: row.type, url };
      const caption = row.caption.trim();
      if (caption) {
        item.caption = caption;
      }
      media.push(item);
    }

    const payload = {
      category_slug: cleanSlug,
      title: cleanTitle,
      summary: summary.trim(),
      description,
      base_price: basePrice.trim() === "" ? null : basePrice.trim(),
      pricing_model: pricingModel,
      currency: currency.trim().toUpperCase() || "EUR",
      fulfillment_mode: fulfillmentMode,
      status,
      attributes,
      media,
    };

    saving = true;
    try {
      const saved = isEdit
        ? await apiRequest<Offering>(`/offerings/${offering!.id}/`, {
            method: "PATCH",
            body: payload,
          })
        : await apiRequest<Offering>("/offerings/", {
            method: "POST",
            body: payload,
          });
      onSaved(saved);
    } catch (err) {
      error = err instanceof ApiError ? err.message : "خطا در ذخیره اطلاعات.";
    } finally {
      saving = false;
    }
  }
</script>

<div class="modal-backdrop" role="dialog" aria-modal="true">
  <div class="card modal-card">
    <div class="modal-header">
      <h3>{isEdit ? `ویرایش مورد #${offering?.id}` : "افزودن مورد جدید"}</h3>
      <button type="button" class="btn btn-sm" onclick={onClose} disabled={saving}>
        بستن
      </button>
    </div>

    {#if error}
      <div class="alert alert-error">{error}</div>
    {/if}

    <form onsubmit={handleSubmit}>
      <div class="grid-2">
        <div class="field">
          <label for="off-title">عنوان *</label>
          <input id="off-title" class="input" type="text" bind:value={title} required />
        </div>

        <div class="field">
          <label for="off-cat">دسته‌بندی (category_slug) *</label>
          <input
            id="off-cat"
            class="input"
            type="text"
            dir="ltr"
            bind:value={categorySlug}
            required
          />
        </div>
      </div>

      <div class="grid-4">
        <div class="field">
          <label for="off-price">قیمت پایه</label>
          <input
            id="off-price"
            class="input"
            type="text"
            dir="ltr"
            placeholder="مثلاً 295000.00"
            bind:value={basePrice}
          />
        </div>

        <div class="field">
          <label for="off-currency">ارز</label>
          <input id="off-currency" class="input" type="text" dir="ltr" bind:value={currency} />
        </div>

        <div class="field">
          <label for="off-pricing">مدل قیمت‌گذاری</label>
          <select id="off-pricing" class="select" bind:value={pricingModel}>
            <option value="fixed">ثابت (fixed)</option>
            <option value="hourly">ساعتی (hourly)</option>
            <option value="starting_from">شروع از (starting_from)</option>
            <option value="negotiable">توافقی (negotiable)</option>
          </select>
        </div>

        <div class="field">
          <label for="off-mode">نوع ارائه</label>
          <select id="off-mode" class="select" bind:value={fulfillmentMode}>
            <option value="lead">ثبت سرنخ (lead)</option>
            <option value="booking">رزرو نوبت (booking)</option>
            <option value="order">سفارش (order)</option>
          </select>
        </div>
      </div>

      <div class="grid-2">
        <div class="field">
          <label for="off-status">وضعیت</label>
          <select id="off-status" class="select" bind:value={status}>
            <option value="active">فعال (active)</option>
            <option value="draft">پیش‌نویس (draft)</option>
            <option value="reserved">رزروشده (reserved)</option>
            <option value="archived">آرشیو (archived)</option>
          </select>
        </div>

        <div class="field">
          <label for="off-summary">خلاصه کوتاه</label>
          <input id="off-summary" class="input" type="text" bind:value={summary} />
        </div>
      </div>

      <div class="field">
        <label for="off-desc">توضیحات کامل</label>
        <textarea id="off-desc" class="textarea" rows="3" bind:value={description}></textarea>
      </div>

      <div class="sub-block">
        <div class="sub-header">
          <h4>ویژگی‌ها (attributes)</h4>
          <button type="button" class="btn btn-sm" onclick={addAttrRow}>+ افزودن ویژگی</button>
        </div>
        {#each attrRows as row (row.id)}
          <div class="kv-row">
            <input
              class="input"
              type="text"
              dir="ltr"
              placeholder="کلید (مثلاً city)"
              bind:value={row.key}
            />
            <input
              class="input"
              type="text"
              placeholder="مقدار (مثلاً Düsseldorf)"
              bind:value={row.value}
            />
            <button
              type="button"
              class="btn btn-sm"
              onclick={() => removeAttrRow(row.id)}
            >
              حذف
            </button>
          </div>
        {/each}
      </div>

      <div class="sub-block">
        <div class="sub-header">
          <h4>رسانه‌ها (media)</h4>
          <button type="button" class="btn btn-sm" onclick={addMediaRow}>+ افزودن رسانه</button>
        </div>
        {#if mediaRows.length === 0}
          <p class="muted">رسانه‌ای ثبت نشده است.</p>
        {/if}
        {#each mediaRows as row (row.id)}
          <div class="media-row">
            <select class="select" bind:value={row.type}>
              <option value="image">تصویر</option>
              <option value="document">فایل (PDF)</option>
              <option value="video">ویدیو</option>
            </select>
            <input
              class="input"
              type="url"
              dir="ltr"
              placeholder="https://..."
              bind:value={row.url}
            />
            <input
              class="input"
              type="text"
              placeholder="کپشن (اختیاری)"
              bind:value={row.caption}
            />
            <button
              type="button"
              class="btn btn-sm"
              onclick={() => removeMediaRow(row.id)}
            >
              حذف
            </button>
          </div>
        {/each}
      </div>

      <div class="modal-actions">
        <button type="button" class="btn" onclick={onClose} disabled={saving}>انصراف</button>
        <button type="submit" class="btn btn-primary" disabled={saving}>
          {saving ? "در حال ذخیره..." : isEdit ? "ذخیره تغییرات" : "ایجاد مورد"}
        </button>
      </div>
    </form>
  </div>
</div>

<style>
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
    max-width: 780px;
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

  .grid-4 {
    display: grid;
    grid-template-columns: repeat(4, minmax(0, 1fr));
    gap: 0.75rem;
  }

  .sub-block {
    border: 1px solid var(--border);
    border-radius: 8px;
    padding: 0.85rem;
    margin-bottom: 1rem;
    background: var(--surface-muted);
  }

  .sub-header {
    display: flex;
    align-items: center;
    justify-content: space-between;
    margin-bottom: 0.6rem;
  }

  .sub-header h4 {
    margin: 0;
    font-size: 0.92rem;
  }

  .kv-row {
    display: grid;
    grid-template-columns: 1fr 1.5fr auto;
    gap: 0.5rem;
    margin-bottom: 0.5rem;
  }

  .media-row {
    display: grid;
    grid-template-columns: 120px 1.6fr 1fr auto;
    gap: 0.5rem;
    margin-bottom: 0.5rem;
  }

  .muted {
    margin: 0;
    font-size: 0.84rem;
    color: var(--text-muted);
  }

  .modal-actions {
    display: flex;
    justify-content: flex-end;
    gap: 0.6rem;
    margin-top: 1rem;
  }

  @media (max-width: 720px) {
    .grid-2,
    .grid-4,
    .kv-row,
    .media-row {
      grid-template-columns: 1fr;
    }
  }
</style>

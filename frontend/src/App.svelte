<!-- File: frontend/src/App.svelte -->
<script lang="ts">
  import { auth } from "./lib/auth.svelte";
  import ContactsView from "./views/ContactsView.svelte";
  import InteractionsView from "./views/InteractionsView.svelte";
  import LoginView from "./views/LoginView.svelte";
  import MenuNodesView from "./views/MenuNodesView.svelte";
  import OfferingsView from "./views/OfferingsView.svelte";
  import SettingsView from "./views/SettingsView.svelte";


  type SectionId = "offerings" | "menu_nodes" | "interactions" | "contacts" | "settings";

  interface NavItem {
    id: SectionId;
    label: string;
    description: string;
  }

  const navItems: NavItem[] = [
    { id: "offerings", label: "کاتالوگ و آگهی‌ها", description: "مدیریت املاک و خدمات" },
    { id: "menu_nodes", label: "ساختار منوها", description: "چیدمان و متن گره‌های ربات" },
    { id: "interactions", label: "سرنخ‌ها و نوبت‌ها", description: "پیگیری مشتریان و رزروها" },
    { id: "contacts", label: "مخاطبین و مشاور", description: "توقف/ادامه ربات و کانال‌ها" },
    { id: "settings", label: "تنظیمات شرکت", description: "حریم خصوصی و واژگان اختصاصی" },
  ];

  const roleLabels: Record<string, string> = {
    superuser: "مدیر کل پلتفرم",
    owner: "مالک شرکت",
    manager: "مدیر",
    agent: "کارشناس",
  };

  let activeSection = $state<SectionId>("offerings");

  $effect(() => {
    auth.bootstrap();
  });

  const currentNav = $derived(
    navItems.find((item) => item.id === activeSection) ?? navItems[0],
  );
</script>

{#if !auth.initialized}
  <div class="boot-screen">در حال بارگذاری پنل مدیریت...</div>
{:else if !auth.authenticated}
  <LoginView />
{:else}
  <div class="layout">
    <aside class="sidebar">
      <div class="brand">
        <div class="brand-name">{auth.tenant?.name ?? "DialogMate"}</div>
        <div class="brand-slug">{auth.tenant?.slug ?? ""}</div>
      </div>

      <nav class="nav">
        {#each navItems as item (item.id)}
          <button
            type="button"
            class={["nav-item", activeSection === item.id && "active"]}
            onclick={() => (activeSection = item.id)}
          >
            <span class="nav-title">{item.label}</span>
            <span class="nav-desc">{item.description}</span>
          </button>
        {/each}
      </nav>

      <div class="sidebar-footer">
        <div class="user-info">
          <div class="user-name">{auth.user?.username}</div>
          <span class="badge">
            {roleLabels[auth.user?.role ?? ""] ?? auth.user?.role}
          </span>
        </div>
        <button
          type="button"
          class="btn btn-sm logout-btn"
          onclick={() => auth.logout()}
          disabled={auth.loading}
        >
          خروج
        </button>
      </div>
    </aside>

    <main class="content">
      <header class="page-header">
        <div>
          <h2>{currentNav.label}</h2>
          <p>{currentNav.description}</p>
        </div>
        {#if !auth.canManageCatalog}
          <span class="badge badge-warning">دسترسی کارشناس (کاتالوگ فقط‌خواندنی)</span>
        {/if}
      </header>

      {#if activeSection === "offerings"}
        <OfferingsView />
      {:else if activeSection === "menu_nodes"}
        <MenuNodesView />
      {:else if activeSection === "interactions"}
        <InteractionsView />
      {:else if activeSection === "contacts"}
        <ContactsView />
      {:else if activeSection === "settings"}
        <SettingsView />
      {/if}
    </main>
  </div>
{/if}

<style>
  .boot-screen {
    min-height: 100vh;
    display: flex;
    align-items: center;
    justify-content: center;
    color: var(--text-muted);
  }

  .layout {
    min-height: 100vh;
    display: grid;
    grid-template-columns: 260px 1fr;
  }

  .sidebar {
    background: var(--primary);
    color: #f8fafc;
    display: flex;
    flex-direction: column;
    padding: 1.25rem 1rem;
  }

  .brand {
    padding: 0.25rem 0.5rem 1.25rem;
    border-bottom: 1px solid rgba(255, 255, 255, 0.14);
    margin-bottom: 1rem;
  }

  .brand-name {
    font-size: 1.1rem;
    font-weight: 700;
    color: #ffffff;
  }

  .brand-slug {
    font-size: 0.8rem;
    color: #cbd5e1;
  }

  .nav {
    display: flex;
    flex-direction: column;
    gap: 0.4rem;
    flex: 1;
  }

  .nav-item {
    display: flex;
    flex-direction: column;
    align-items: flex-start;
    gap: 0.15rem;
    text-align: right;
    border: 1px solid transparent;
    background: transparent;
    color: #e2e8f0;
    padding: 0.65rem 0.75rem;
    border-radius: 8px;
  }

  .nav-item:hover {
    background: rgba(255, 255, 255, 0.08);
  }

  .nav-item.active {
    background: rgba(200, 155, 60, 0.2);
    border-color: rgba(200, 155, 60, 0.6);
    color: #ffffff;
  }

  .nav-title {
    font-weight: 600;
    font-size: 0.92rem;
  }

  .nav-desc {
    font-size: 0.76rem;
    color: #cbd5e1;
  }

  .sidebar-footer {
    border-top: 1px solid rgba(255, 255, 255, 0.14);
    padding-top: 1rem;
    display: flex;
    align-items: center;
    justify-content: space-between;
    gap: 0.5rem;
  }

  .user-info {
    display: flex;
    flex-direction: column;
    gap: 0.25rem;
  }

  .user-name {
    font-size: 0.88rem;
    font-weight: 600;
  }

  .logout-btn {
    background: rgba(255, 255, 255, 0.12);
    border-color: rgba(255, 255, 255, 0.25);
    color: #ffffff;
  }

  .logout-btn:hover:not(:disabled) {
    background: rgba(255, 255, 255, 0.2);
  }

  .content {
    padding: 1.5rem 2rem;
  }

  .page-header {
    display: flex;
    align-items: center;
    justify-content: space-between;
    gap: 1rem;
    margin-bottom: 1.25rem;
  }

  .page-header h2 {
    margin: 0;
    font-size: 1.3rem;
  }

  .page-header p {
    margin: 0.2rem 0 0;
    color: var(--text-muted);
    font-size: 0.88rem;
  }

  @media (max-width: 840px) {
    .layout {
      grid-template-columns: 1fr;
    }

    .content {
      padding: 1rem;
    }
  }
</style>

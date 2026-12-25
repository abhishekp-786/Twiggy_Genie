(() => {
  const app = document.querySelector("#app");
  const state = {
    token: localStorage.getItem("twiggy_token") || "",
    profile: null,
    cartCount: 0,
    pendingCheckout: null,
    chat: [],
    pendingAssistant: null,
    assistantNeedsSecondApproval: false,
  };
  const navItems = [
    ["/dashboard", "⌂", "Overview"],
    ["/restaurants", "◉", "Restaurants"],
    ["/cart", "▣", "My cart"],
    ["/orders", "◷", "My orders"],
    ["/assistant", "✦", "Assistant"],
    ["/weather", "☼", "Weather"],
    ["/preferences", "♡", "Preferences"],
    ["/profile", "⚙", "Profile"],
  ];

  class ApiError extends Error {
    constructor(message, status, body) {
      super(message);
      this.status = status;
      this.body = body;
    }
  }

  const escapeHtml = value => String(value ?? "").replace(/[&<>"']/g, char => ({
    "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;",
  })[char]);
  const cleanCatalog = value => String(value ?? "").replace(/<\/?untrusted_catalog_data>/gi, "");
  const money = value => `₹${Number(value || 0).toLocaleString("en-IN", {maximumFractionDigits: 2})}`;
  const routePath = () => (location.hash.replace(/^#/, "") || "/dashboard").split("?")[0];
  const apiErrorText = body => {
    const detail = body?.detail;
    if (typeof detail === "string") return detail;
    if (detail?.message) return detail.message;
    if (detail?.code) return detail.code.replaceAll("_", " ").toLowerCase();
    if (Array.isArray(detail)) return detail.map(item => item.msg).join(", ");
    return "The request could not be completed.";
  };

  async function api(path, options = {}) {
    const headers = new Headers(options.headers || {});
    if (state.token) headers.set("Authorization", `Bearer ${state.token}`);
    if (options.body && !headers.has("Content-Type")) headers.set("Content-Type", "application/json");
    const response = await fetch(path, {...options, headers});
    const contentType = response.headers.get("content-type") || "";
    const body = response.status === 204 ? null
      : contentType.includes("json") ? await response.json() : await response.text();
    if (!response.ok) {
      const error = new ApiError(apiErrorText(body), response.status, body);
      if (response.status === 401 && state.token) {
        setToken("");
        state.profile = null;
        state.cartCount = 0;
        if (routePath() !== "/login" && routePath() !== "/register") {
          location.hash = "#/login";
        }
      }
      throw error;
    }
    return body;
  }

  function notify(message, type = "") {
    const target = document.querySelector("#toast");
    if (!target) return;
    target.className = `notice ${type}`.trim();
    target.textContent = message;
    target.hidden = !message;
  }

  function setToken(value) {
    state.token = value;
    if (value) localStorage.setItem("twiggy_token", value);
    else localStorage.removeItem("twiggy_token");
  }

  function setCartCount(cart) {
    state.cartCount = cart.items.reduce((sum, item) => sum + item.quantity, 0);
    const count = document.querySelector(".cart-count");
    if (count) count.textContent = String(state.cartCount);
  }

  function headingFor(path) {
    if (path === "/dashboard") return "Overview";
    if (path === "/restaurants") return "Find restaurants";
    if (path.startsWith("/restaurants/")) return "Restaurant menu";
    if (path === "/cart") return "Your cart";
    if (path === "/orders") return "Order history";
    if (path.startsWith("/orders/")) return "Order tracking";
    if (path === "/assistant") return "Genie assistant";
    if (path === "/weather") return "Weather & meal idea";
    if (path === "/preferences") return "Your preferences";
    if (path === "/profile") return "Your profile";
    return "Twiggy Genie";
  }

  function renderShell(path, content = '<div class="empty-state">Loading your page…</div>') {
    const links = navItems.map(([href, icon, label]) => `
      <a class="nav-link ${path === href || (href === "/restaurants" && path.startsWith("/restaurants/")) || (href === "/orders" && path.startsWith("/orders/")) ? "active" : ""}" href="#${href}">
        <span class="nav-icon" aria-hidden="true">${icon}</span><span>${label}</span>
      </a>`).join("") + `
      <button type="button" class="nav-link nav-button" data-action="logout"><span class="nav-icon" aria-hidden="true">↪</span><span>Sign out</span></button>`;
    app.innerHTML = `
      <div class="app-shell">
        <aside class="sidebar">
          <a class="brand" href="#/dashboard"><span class="brand-mark">T</span><span><strong>Twiggy Genie</strong><small>Thoughtful food ordering</small></span></a>
          <nav aria-label="Main navigation">
            <p class="nav-label">Workspace</p><div class="nav-list">${links}</div>
          </nav>
          <div class="sidebar-bottom">
            <div class="user-chip"><strong>${escapeHtml(accountLabel(state.profile?.username))}</strong>${escapeHtml(state.profile?.city || "")}</div>
          </div>
        </aside>
        <div class="main-area">
          <header class="topbar">
            <div><div class="eyebrow">Good food, thoughtfully chosen</div><h1>${escapeHtml(headingFor(path))}</h1></div>
            <div class="topbar-actions">
              <a class="button secondary cart-shortcut" href="#/cart" aria-label="Open cart">Cart <span class="cart-count">${state.cartCount}</span></a>
            </div>
          </header>
          <main class="content"><div id="toast" role="status" aria-live="polite" hidden></div><div id="page-content">${content}</div></main>
        </div>
      </div>`;
  }

  function renderAuth(mode, message = "") {
    const registering = mode === "register";
    app.innerHTML = `
      <main class="auth-page">
        <section class="auth-art">
          <a class="brand" href="#/login"><span class="brand-mark">T</span><span><strong>Twiggy Genie</strong><small>Food ordering with care</small></span></a>
          <h1>A little more joy in every meal.</h1>
          <p>Discover local restaurants, find dishes that fit your preferences, and stay in control from cart to delivery.</p>
          <div class="auth-highlights"><span>Diet and allergen checks on every order</span><span>Review the full total before approval</span><span>Track your order from kitchen to door</span></div>
        </section>
        <section class="auth-card-wrap">
          <div class="auth-card">
            <h2>${registering ? "Create your account" : "Welcome back"}</h2>
            <p>${registering ? "Set up your food preferences to get started." : "Sign in to browse restaurants and manage your orders."}</p>
            <div id="auth-notice" class="notice error" ${message ? "" : "hidden"}>${escapeHtml(message)}</div>
            <form class="auth-form" data-form="${registering ? "register" : "login"}">
              ${registering ? `
                <div class="field"><label for="username">Username</label><input id="username" name="username" required minlength="2" maxlength="80" autocomplete="username"></div>
                <div class="field"><label for="password">Password</label><input id="password" name="password" type="password" required minlength="8" autocomplete="new-password"></div>
                <div class="field"><label for="city">Delivery city</label>
                  <select id="city" name="city" required>
                    <option value="">Choose your city</option>
                    ${["Bengaluru", "Mumbai", "Delhi", "Hyderabad", "Chennai", "Pune"].map(city => `<option>${city}</option>`).join("")}
                  </select>
                </div>
                <div class="field"><label for="diet">Diet preference</label>
                  <select id="diet" name="diet"><option value="veg">Vegetarian</option><option value="egg">Vegetarian + egg</option><option value="nonveg">Non-vegetarian</option><option value="jain">Jain</option></select>
                </div>
                <div class="field"><label for="allergens">Allergens to avoid</label><input id="allergens" name="allergens" placeholder="e.g. peanuts, gluten"><small class="muted">Separate multiple allergens with commas. We’ll use these as ordering safeguards.</small></div>
                <div class="field"><label for="budget">Meal budget (₹, optional)</label><input id="budget" name="budget" type="number" min="0" step="1" placeholder="No limit"></div>
                <div class="field"><label for="address">Saved delivery address (optional)</label><input id="address" name="address" maxlength="500" placeholder="Your delivery address" autocomplete="street-address"></div>
                <p class="auth-hint">You can add an address later in Profile. Your diet, allergens, city, and budget guide recommendations and are checked at checkout.</p>
              ` : `
                <div class="field"><label for="username">Username</label><input id="username" name="username" required autocomplete="username"></div>
                <div class="field"><label for="password">Password</label><input id="password" name="password" type="password" required autocomplete="current-password"></div>
              `}
              <button class="button" type="submit">${registering ? "Create account" : "Sign in"}</button>
            </form>
            <div class="auth-switch">${registering ? "Already have an account?" : "New to Twiggy Genie?"}
              <a href="#/${registering ? "login" : "register"}">${registering ? "Sign in" : "Create an account"}</a>
            </div>
            <p class="footer-note">Local demo app. Keep your account token private and do not use demo credentials outside this instance.</p>
          </div>
        </section>
      </main>`;
  }

  function pageError(error) {
    return `<div class="empty-state"><strong>Couldn't load this page</strong>${escapeHtml(error.message || "Please try again.")}<div style="margin-top:14px"><button type="button" class="secondary" data-action="reload-page">Try again</button></div></div>`;
  }

  const strip = value => cleanCatalog(value).trim();
  const accountLabel = username => {
    const value = String(username || "").trim();
    if (!value) return "Your account";
    if (value.includes("@")) return "Foodie";
    if (/^demo_case_\d+$/i.test(value)) return "Demo diner";
    return value.length > 32 ? `${value.slice(0, 29)}…` : value;
  };
  const cuisineEmoji = cuisine => {
    const name = String(cuisine || "").toLowerCase();
    if (name.includes("south") || name.includes("dosa")) return "🥞";
    if (name.includes("chinese") || name.includes("asian")) return "🥢";
    if (name.includes("pizza") || name.includes("italian")) return "🍕";
    if (name.includes("cafe") || name.includes("bakery")) return "🥐";
    if (name.includes("dessert") || name.includes("sweet")) return "🍰";
    if (name.includes("biryani")) return "🍲";
    return "🍛";
  };
  const dishEmoji = dish => dish.veg_type === "nonveg" ? "🍗" : dish.veg_type === "egg" ? "🥚" : "🥗";
  const orderStatuses = ["PLACED", "CONFIRMED", "PREPARING", "OUT_FOR_DELIVERY", "DELIVERED"];
  const statusClass = status => `status-${String(status || "").toLowerCase().replaceAll("_", "-")}`;
  const orderProgress = status => {
    const active = orderStatuses.indexOf(status);
    return `<div class="progress-track" aria-label="Order progress">${orderStatuses.map((step, index) => `<span class="progress-item ${index <= active ? "done" : ""}">${step.replaceAll("_", " ")}</span>`).join("")}</div>`;
  };
  const checkoutSteps = active => `<div class="stepper" aria-label="Checkout steps">${["Cart", "Review", "Approve"].map((step, index) => `<div class="step ${index + 1 < active ? "done" : index + 1 === active ? "active" : ""}"><span class="step-number">${index + 1}</span>${step}</div>`).join("")}</div>`;

  const renderRestaurantCards = restaurants => restaurants.length ? `
    <div class="card-grid">${restaurants.map(restaurant => `
      <article class="restaurant-card">
        <div class="restaurant-art tone-${Number(String(restaurant.id).replace(/\D/g, "")) % 5}"><span aria-hidden="true">${cuisineEmoji(restaurant.cuisine)}</span></div>
        <div class="restaurant-top"><h3>${escapeHtml(strip(restaurant.name))}</h3><span class="badge ${restaurant.is_open ? "green" : "red"}">${restaurant.is_open ? "Open" : "Closed"}</span></div>
        <p class="description">${escapeHtml(`${restaurant.cuisine || "Local cuisine"} served in ${restaurant.city || "your area"}.`)}</p>
        <div class="meta-row">
          <span class="badge">${escapeHtml(restaurant.cuisine)}</span>
          <span class="badge">★ ${escapeHtml(restaurant.rating)}</span>
          <span class="badge">${escapeHtml(restaurant.city)}</span>
          <span class="badge">Price band ${escapeHtml(restaurant.price_band)}</span>
        </div>
        <div class="card-action-row"><span class="muted">${restaurant.is_open ? "Ready to explore" : "Menu preview"}</span><a class="button small ${restaurant.is_open ? "" : "secondary"}" href="#/restaurants/${encodeURIComponent(restaurant.id)}">${restaurant.is_open ? "View menu →" : "See menu →"}</a></div>
      </article>`).join("")}</div>` : `<div class="empty-state"><strong>No restaurants found</strong>Change the filters and try again.</div>`;

  async function restaurantsPage() {
    const params = new URLSearchParams(location.hash.split("?")[1] || "");
    const city = params.get("city") || state.profile.city || "";
    const q = params.get("query") || "";
    const cuisine = params.get("cuisine") || "";
    const open = params.get("is_open") || "";
    const query = new URLSearchParams();
    if (city) query.set("city", city);
    if (q) query.set("query", q);
    if (cuisine) query.set("cuisine", cuisine);
    if (open) query.set("is_open", open);
    const restaurants = await api(`/api/v1/restaurants${query.size ? `?${query}` : ""}`);
    const cuisines = [...new Set(restaurants.map(restaurant => restaurant.cuisine).filter(Boolean))].slice(0, 5);
    return `
      <div class="page-heading"><div><h2>Explore local favorites</h2><p>Search by name, cuisine, or city. Open a restaurant to browse its menu and add a dish.</p></div></div>
      <div class="helper-note"><span aria-hidden="true">📍</span><div><strong>Ordering area: ${escapeHtml(state.profile.city)}</strong><br>Restaurants in this city are eligible for your account. Search results outside it can be browsed but cannot be added to your cart.</div></div>
      <form class="filters" data-form="restaurant-search">
        <div class="field"><label for="restaurant-query">Restaurant or cuisine</label><input id="restaurant-query" name="query" value="${escapeHtml(q)}" placeholder="Search restaurants, cuisine…"></div>
        <div class="field"><label for="restaurant-city">City</label><input id="restaurant-city" name="city" value="${escapeHtml(city)}" placeholder="City"></div>
        <div class="field"><label for="restaurant-cuisine">Cuisine</label><input id="restaurant-cuisine" name="cuisine" value="${escapeHtml(cuisine)}" placeholder="e.g. Indian"></div>
        <div class="field"><label for="open-filter">Availability</label><select id="open-filter" name="is_open"><option value="">All</option><option value="true" ${open === "true" ? "selected" : ""}>Open now</option><option value="false" ${open === "false" ? "selected" : ""}>Closed</option></select></div>
        <button type="submit">Search</button>
      </form>
      <div class="quick-filters"><span>Quick filters</span><button type="button" class="filter-chip ${open === "true" ? "active" : ""}" data-action="quick-open">${open === "true" ? "✓ " : ""}Open now</button>${cuisines.map(item => `<button type="button" class="filter-chip" data-action="quick-cuisine" data-cuisine="${escapeHtml(item)}">${cuisineEmoji(item)} ${escapeHtml(item)}</button>`).join("")}<button type="button" class="filter-chip" data-action="clear-restaurant-filters">Reset</button></div>
      <div class="section-title"><h3>${restaurants.length} place${restaurants.length === 1 ? "" : "s"} to try</h3><span class="muted">Top rated first · ${escapeHtml(city)}</span></div>
      ${renderRestaurantCards(restaurants)}`;
  }

  async function restaurantPage(id) {
    const params = new URLSearchParams(location.hash.split("?")[1] || "");
    const query = new URLSearchParams();
    for (const key of ["veg_type", "jain_friendly", "max_price", "max_spice", "max_prep_minutes"]) {
      const value = params.get(key);
      if (value) query.set(key, value);
    }
    const allergenList = params.get("exclude_allergens");
    if (allergenList) allergenList.split(",").map(value => value.trim()).filter(Boolean).forEach(value => query.append("exclude_allergens", value));
    const data = await api(`/api/v1/restaurants/${encodeURIComponent(id)}/menu${query.size ? `?${query}` : ""}`);
    const restaurant = data.restaurant;
    const dishes = data.dishes || [];
    return `
      <div class="page-heading"><div><h2>${escapeHtml(strip(restaurant.name))}</h2><p>${escapeHtml(restaurant.cuisine)} · ${escapeHtml(restaurant.city)} · ★ ${escapeHtml(restaurant.rating)}</p></div><a class="button secondary small" href="#/restaurants">← All restaurants</a></div>
      ${!restaurant.is_open ? '<div class="notice">This restaurant is currently closed. You can view its menu, but checkout is not available.</div>' : ""}
      <div class="helper-note"><span aria-hidden="true">🛡️</span><div><strong>Your food profile stays in control.</strong><br>Use these filters to explore. Your registered diet, allergens, city, and budget are checked again by the server when you add a dish and prepare checkout.</div></div>
      <form class="filters menu-filters" data-form="menu-filter">
        <div class="field"><label for="veg-filter">Dish type</label><select id="veg-filter" name="veg_type"><option value="">Any</option><option value="veg" ${params.get("veg_type") === "veg" ? "selected" : ""}>Vegetarian</option><option value="egg" ${params.get("veg_type") === "egg" ? "selected" : ""}>Contains egg</option><option value="nonveg" ${params.get("veg_type") === "nonveg" ? "selected" : ""}>Non-vegetarian</option></select></div>
        <label class="filter-check"><input type="checkbox" name="jain_friendly" value="true" ${params.get("jain_friendly") === "true" ? "checked" : ""}> Jain-friendly only</label>
        <div class="field"><label for="max-price">Max price (₹)</label><input id="max-price" name="max_price" type="number" min="0" value="${escapeHtml(params.get("max_price") || "")}" placeholder="Any price"></div>
        <div class="field"><label for="max-spice">Maximum spice (0–5)</label><select id="max-spice" name="max_spice"><option value="">Any</option>${[0,1,2,3,4,5].map(n => `<option value="${n}" ${params.get("max_spice") === String(n) ? "selected" : ""}>${n}</option>`).join("")}</select></div>
        <div class="field"><label for="exclude-allergens">Exclude allergens</label><input id="exclude-allergens" name="exclude_allergens" value="${escapeHtml(allergenList || "")}" placeholder="e.g. peanuts, gluten"></div>
        <div class="field"><label for="max-prep">Max prep minutes</label><input id="max-prep" name="max_prep_minutes" type="number" min="0" value="${escapeHtml(params.get("max_prep_minutes") || "")}" placeholder="Any"></div>
        <button type="submit">Apply filters</button><button type="button" class="secondary" data-action="clear-menu-filters">Reset filters</button>
      </form>
      <div class="section-title"><h3>Menu</h3><span class="muted">${dishes.length} dish${dishes.length === 1 ? "" : "es"}</span></div>
      ${dishes.length ? `<div class="card-grid">${dishes.map(dish => `
        <article class="dish-card">
          <div class="dish-art"><span aria-hidden="true">${dishEmoji(dish)}</span></div>
          <div class="dish-top"><h3>${escapeHtml(strip(dish.name))}</h3><strong>${money(dish.price)}</strong></div>
          <p>${escapeHtml(dish.veg_type)}${dish.jain_friendly ? " · Jain-friendly" : ""} · ${escapeHtml(dish.prep_minutes)} min prep</p>
          <div class="meta-row"><span class="badge">Spice ${escapeHtml(dish.spice_level)}/5</span><span class="badge">★ ${escapeHtml(dish.rating)}</span>${(dish.allergens || []).map(item => `<span class="badge red">${escapeHtml(item)}</span>`).join("")}</div>
          <div class="card-action-row"><span class="muted">Cooked in about ${escapeHtml(dish.prep_minutes)} min</span><button type="button" class="small" data-action="add-dish" data-dish-id="${escapeHtml(dish.id)}" ${!restaurant.is_open ? "disabled" : ""}>＋ Add</button></div>
        </article>`).join("")}</div>` : '<div class="empty-state"><strong>No dishes match these filters</strong>Try widening your menu filters.</div>'}`;
  }

  async function dashboardPage() {
    const {cart, orders, order_count: orderCount, preferences} = await api("/api/v1/dashboard");
    setCartCount(cart);
    return `
      <section class="hero">
        <div class="hero-copy">
          <div class="hero-kicker">A good meal is just a few clicks away</div>
          <h2>Find the meal that feels right.</h2>
          <p>Browse local favorites, see what fits your food profile, and review every detail before you approve an order.</p>
          <a class="button" href="#/restaurants">Explore restaurants <span aria-hidden="true">→</span></a>
        </div>
        <div class="hero-visual" aria-hidden="true"><span>🍛</span></div>
      </section>
      <div class="stat-grid">
        <div class="stat-card"><span><i class="stat-icon" aria-hidden="true">▣</i>Items in your cart</span><strong>${cart.items.reduce((sum, item) => sum + item.quantity, 0)}</strong><a class="stat-link" href="#/cart">Review cart →</a></div>
        <div class="stat-card"><span><i class="stat-icon" aria-hidden="true">◷</i>Orders placed</span><strong>${orderCount}</strong><a class="stat-link" href="#/orders">See your orders →</a></div>
        <div class="stat-card"><span><i class="stat-icon" aria-hidden="true">♡</i>Favorite dishes</span><strong>${preferences.frequent_dishes.length}</strong><a class="stat-link" href="#/preferences">View favorites →</a></div>
      </div>
      <div class="section-title"><div><h3>How ordering works</h3><span class="muted">You stay in control at every step.</span></div></div>
      <div class="journey-strip">
        <div class="journey-step"><span>01</span><strong>Choose</strong><small>Explore restaurants and dishes.</small></div>
        <div class="journey-arrow" aria-hidden="true">→</div>
        <div class="journey-step"><span>02</span><strong>Review</strong><small>Check your cart, address, and total.</small></div>
        <div class="journey-arrow" aria-hidden="true">→</div>
        <div class="journey-step"><span>03</span><strong>Approve</strong><small>Place only after you confirm.</small></div>
      </div>
      <div class="section-title"><div><h3>Shortcuts for you</h3><span class="muted">Jump straight to what you need.</span></div></div>
      <div class="card-grid">
        <a class="feature-card panel" href="#/assistant"><span class="feature-icon">✦</span><h3>Ask the Genie</h3><p class="muted">Tell it your craving, budget, or dietary needs.</p><span class="feature-link">Start a conversation →</span></a>
        <a class="feature-card panel" href="#/orders"><span class="feature-icon">◷</span><h3>Track your orders</h3><p class="muted">See order details and delivery progress.</p><span class="feature-link">Open order history →</span></a>
        <a class="feature-card panel" href="#/weather"><span class="feature-icon">☼</span><h3>Weather meal idea</h3><p class="muted">Get a suggestion based on your city’s weather.</p><span class="feature-link">Get today’s idea →</span></a>
        <a class="feature-card panel" href="#/profile"><span class="feature-icon">⚙</span><h3>Your food profile</h3><p class="muted">Review your diet, allergens, budget, and address.</p><span class="feature-link">View your profile →</span></a>
      </div>
      ${orders.length ? `<div class="section-title"><h3>Recent order</h3><a href="#/orders">View all →</a></div>${renderOrderCards(orders.slice(0, 2))}` : ""}`;
  }

  function renderOrderCards(orders) {
    if (!orders.length) return '<div class="empty-state"><span class="empty-emoji" aria-hidden="true">🍽️</span><strong>No orders yet</strong>Your next favorite meal is waiting. Explore restaurants, add a dish, and review it before approving checkout.<div style="margin-top:16px"><a class="button" href="#/restaurants">Explore restaurants →</a></div></div>';
    return `<div class="card-grid">${orders.map(order => `
      <article class="order-card">
        <div class="order-top"><div><h3>Order ${escapeHtml(order.id)}</h3><p>${escapeHtml(new Date(order.created_at).toLocaleString())}</p></div><span class="status-pill ${statusClass(order.status)}">${escapeHtml(String(order.status).replaceAll("_", " "))}</span></div>
        <p>${(order.items || []).map(item => `${escapeHtml(item.quantity)} × ${escapeHtml(strip(item.name || item.dish_id))}`).join(", ")}</p>
        ${orderProgress(order.status)}
        <div class="summary-row total"><span>Total</span><span>${money(order.total_amount)}</span></div>
        <div class="card-action-row"><span class="muted">Delivery details & updates</span><a class="button secondary small" href="#/orders/${encodeURIComponent(order.id)}">Track →</a></div>
      </article>`).join("")}</div>`;
  }

  async function cartPage() {
    const cart = await api("/api/v1/cart");
    setCartCount(cart);
    const rows = cart.items.map(item => `
      <div class="cart-line">
        <div><strong>${escapeHtml(strip(item.name))}</strong><small>${money(item.price)} each · line total ${money(item.line_total)}</small></div>
        <form class="quantity-form" data-form="quantity" data-dish-id="${escapeHtml(item.id)}"><input aria-label="Quantity" name="quantity" type="number" min="1" max="99" value="${escapeHtml(item.quantity)}"><button class="secondary small" type="submit">Update</button></form>
        <button class="danger small" type="button" data-action="remove-item" data-dish-id="${escapeHtml(item.id)}">Remove</button>
      </div>`).join("");
    const confirmation = state.pendingCheckout ? `
      <div class="confirm-box">
        <h3>${state.pendingCheckout.highValueStep ? "One more approval needed" : "Your order is ready to review"}</h3>
        <p>Nothing is placed until you select the approval button below.</p>
        <p>Restaurant: <strong>${escapeHtml(strip(state.pendingCheckout.restaurant?.name))}</strong><br>
        Deliver to: ${escapeHtml(state.pendingCheckout.delivery_address)}<br>
        Estimated delivery: ${escapeHtml((state.pendingCheckout.eta || []).length ? Math.min(...state.pendingCheckout.eta.map(item => item.eta_minutes)) : "—")} minutes</p>
        <ul class="confirm-items">${state.pendingCheckout.items.map(item => `<li>${escapeHtml(item.quantity)} × ${escapeHtml(strip(item.name))} — ${money(item.line_total)}</li>`).join("")}</ul>
        <div class="summary-row total"><span>Order total</span><span>${money(state.pendingCheckout.total_amount)}</span></div>
        ${state.pendingCheckout.asks_again_above_2000 ? '<div class="notice">Orders above ₹2,000 require a separate second approval.</div>' : ""}
        <button type="button" data-action="confirm-checkout">${state.pendingCheckout.highValueStep ? "Approve high-value order (second approval)" : "I approve — place order"}</button>
        <button type="button" class="secondary" data-action="cancel-checkout">Cancel</button>
      </div>` : "";
    return `
      <div class="page-heading"><div><h2>Your cart</h2><p>Items from one restaurant per order. Review quantities before checkout.</p></div>${cart.items.length ? '<button class="secondary small" type="button" data-action="clear-cart">Clear cart</button>' : ""}</div>
      ${checkoutSteps(state.pendingCheckout?.highValueStep ? 3 : state.pendingCheckout ? 2 : 1)}
      ${cart.items.length ? `
        <div class="cart-layout">
          <section class="panel"><div class="section-title" style="margin-top:0"><h3>${escapeHtml(strip(cart.restaurant?.name || ""))}</h3><span class="badge">${cart.items.length} item type${cart.items.length === 1 ? "" : "s"}</span></div>${rows}</section>
          <aside class="panel summary-panel"><h3 style="margin-top:0">Order summary</h3><div class="summary-row"><span>Subtotal</span><strong>${money(cart.total_amount)}</strong></div><div class="summary-row total"><span>Total</span><span>${money(cart.total_amount)}</span></div>
            <div class="field" style="margin-top:14px"><label for="checkout-address">Delivery address</label><input id="checkout-address" value="${escapeHtml(state.profile.address || "")}" readonly><small class="muted">Change your saved address in Profile before checkout.</small></div>
            <div class="helper-note"><span aria-hidden="true">🔒</span><div>Your total, delivery area, diet, and allergens are checked again before an order can be prepared.</div></div>
            <button type="button" style="width:100%;margin-top:4px" data-action="prepare-checkout" ${state.pendingCheckout ? "disabled" : ""}>${state.pendingCheckout ? "Review below" : "Continue to review →"}</button>
            ${confirmation}
          </aside>
        </div>` : `<div class="empty-state"><span class="empty-emoji" aria-hidden="true">🧺</span><strong>Your cart is ready for something delicious</strong>Browse a restaurant, add a dish, and come back here to adjust quantities before checkout.<div style="margin-top:16px"><a class="button" href="#/restaurants">Browse restaurants →</a></div></div>`}`;
  }

  async function ordersPage() {
    const orders = await api("/api/v1/orders");
    const status = new URLSearchParams(location.hash.split("?")[1] || "").get("status") || "";
    const visibleOrders = status ? orders.filter(order => order.status === status) : orders;
    return `
      <div class="page-heading"><div><h2>Your orders</h2><p>Choose an order to see its items, address, and delivery timeline.</p></div><button class="secondary small" data-action="reload-page">↻ Refresh</button></div>
      <div class="quick-filters"><span>Show</span><button type="button" class="filter-chip ${!status ? "active" : ""}" data-action="order-filter">All orders</button>${orderStatuses.map(item => `<button type="button" class="filter-chip ${status === item ? "active" : ""}" data-action="order-filter" data-status="${item}">${item.replaceAll("_", " ")}</button>`).join("")}</div>
      <div class="section-title"><h3>${visibleOrders.length} order${visibleOrders.length === 1 ? "" : "s"}</h3><span class="muted">Newest first</span></div>
      ${visibleOrders.length ? renderOrderCards(visibleOrders) : orders.length ? '<div class="empty-state"><strong>No orders in this status</strong>Choose another filter to see more of your orders.</div>' : renderOrderCards([])}`;
  }

  async function orderPage(id) {
    const order = await api(`/api/v1/orders/${encodeURIComponent(id)}`);
    return `
      <div class="page-heading"><div><h2>Order ${escapeHtml(order.id)}</h2><p>Placed ${escapeHtml(new Date(order.created_at).toLocaleString())}</p></div><span class="status-pill ${statusClass(order.status)}">${escapeHtml(order.status.replaceAll("_", " "))}</span></div>
      ${orderProgress(order.status)}
      <div class="helper-note"><span aria-hidden="true">🚚</span><div><strong>Follow your order.</strong><br>Use Live status updates to watch the server send each delivery milestone.</div></div>
      <div class="cart-layout">
        <section class="panel"><div class="section-title" style="margin-top:0"><h3>Items</h3><span class="badge">${escapeHtml(order.status)}</span></div>
          ${(order.items || []).map(item => `<div class="cart-line"><div><strong>${escapeHtml(item.quantity)} × ${escapeHtml(strip(item.name || item.dish_id))}</strong><small>${money(item.price)} each</small></div><strong>${money(Number(item.price) * Number(item.quantity))}</strong></div>`).join("")}
          <div class="summary-row total"><span>Order total</span><span>${money(order.total_amount)}</span></div>
          <p class="muted">Delivery address: ${escapeHtml(order.delivery_address)}</p>
          <button class="secondary small" data-action="track-order" data-order-id="${escapeHtml(order.id)}">Live status updates</button>
          <div id="live-status" class="notice" hidden></div>
        </section>
        <aside class="panel"><h3 style="margin-top:0">Status timeline</h3><ol class="event-list">${(order.events || []).map(event => `<li><strong>${escapeHtml(event.status)}</strong><br>${escapeHtml(new Date(event.created_at).toLocaleString())}</li>`).join("")}</ol></aside>
      </div>`;
  }

  async function profilePage() {
    const profile = await api("/api/v1/auth/me");
    state.profile = profile;
    return `
      <div class="page-heading"><div><h2>Account & delivery</h2><p>Your food requirements are enforced when dishes are added and orders are checked.</p></div></div>
      <div class="profile-banner"><span class="avatar">${escapeHtml(profile.username.slice(0, 1).toUpperCase())}</span><div><strong>${escapeHtml(profile.username)}’s food profile</strong><span>Personalized for ${escapeHtml(profile.city)} · Your safeguards are checked at checkout</span></div></div>
      <div class="profile-grid">
        <section class="panel"><div class="section-title" style="margin-top:0"><h3>Food profile</h3><span class="badge green">Active safeguards</span></div><div class="profile-details">
          <div class="detail-item"><span>Username</span><strong>${escapeHtml(profile.username)}</strong></div>
          <div class="detail-item"><span>City</span><strong>${escapeHtml(profile.city)}</strong></div>
          <div class="detail-item"><span>Diet</span><strong>${escapeHtml(profile.diet)}</strong></div>
          <div class="detail-item"><span>Budget limit</span><strong>${profile.budget == null ? "Not set" : money(profile.budget)}</strong></div>
          <div class="detail-item"><span>Allergens to avoid</span><strong>${escapeHtml((profile.allergens || []).join(", ") || "None listed")}</strong></div>
          <div class="detail-item"><span>Address</span><strong>${escapeHtml(profile.address || "Not set")}</strong></div>
        </div><p class="footer-note">Diet, allergen, city, and budget are set when you register. This demo currently lets you update your saved delivery address here.</p></section>
        <section class="panel"><h3 style="margin-top:0">Saved delivery address</h3><form class="auth-form" data-form="profile">
          <div class="field"><label for="profile-address">Address</label><textarea id="profile-address" name="address" required maxlength="500">${escapeHtml(profile.address || "")}</textarea></div>
          <button type="submit">Save address</button>
        </form></section>
      </div>`;
  }

  async function preferencesPage() {
    const preferences = await api("/api/v1/preferences");
    const dishes = preferences.frequent_dishes || [];
    return `
      <div class="page-heading"><div><h2>Your favorites</h2><p>Frequently ordered dishes are calculated from your order history.</p></div></div>
      <div class="helper-note"><span aria-hidden="true">♡</span><div>These are ranked from your completed order history. Favorites update automatically when you place more orders.</div></div>
      ${dishes.length ? `<div class="card-grid">${dishes.map((dish, index) => `<article class="dish-card favorite-card"><span class="favorite-rank">#${index + 1}</span><div class="dish-art"><span aria-hidden="true">🍽️</span></div><div class="dish-top"><h3>${escapeHtml(strip(dish.name))}</h3><span class="badge">${escapeHtml(dish.order_count)} orders</span></div><p>Dish ID: ${escapeHtml(dish.id)}</p></article>`).join("")}</div>` : '<div class="empty-state"><span class="empty-emoji" aria-hidden="true">♡</span><strong>Your favorites will appear here</strong>Place an order and we’ll show the dishes you order most often.<div style="margin-top:16px"><a class="button" href="#/restaurants">Discover something new →</a></div></div>'}`;
  }

  async function weatherPage() {
    const data = await api("/api/v1/weather");
    return `
      <div class="page-heading"><div><h2>Meal idea for ${escapeHtml(data.city)}</h2><p>Current conditions and a simple suggestion for your next meal.</p></div><button class="secondary small" data-action="reload-page">Refresh weather</button></div>
      <section class="hero weather-hero"><div class="hero-copy"><div class="hero-kicker">Right now in ${escapeHtml(data.city)}</div><h2>${escapeHtml(data.temperature_c)}°C · ${escapeHtml(data.condition)}</h2><p>${escapeHtml(data.suggestion)}</p><a class="button" href="#/restaurants">Find a restaurant →</a></div><div class="hero-visual" aria-hidden="true"><span>${String(data.condition).toLowerCase().includes("rain") ? "🌧️" : String(data.condition).toLowerCase().includes("cloud") ? "⛅" : "☀️"}</span></div></section>
      <p class="footer-note">Weather comes from the live Open-Meteo service. If it is unavailable, you can still browse and order from the catalog.</p>`;
  }

  function chatPage() {
    const bubbles = state.chat.map(item => `<div class="chat-bubble ${item.role}">${escapeHtml(item.text)}</div>${item.trace?.length ? `<details class="trace"><summary>Tool-call & guardrail trace</summary><pre>${escapeHtml(JSON.stringify(item.trace, null, 2))}</pre></details>` : ""}`).join("");
    const approval = state.pendingAssistant ? `<div class="chat-actions"><div class="notice">${state.assistantNeedsSecondApproval ? "This order is above ₹2,000. Review the total and approve once more as a separate step." : `Review the itemized order summary. Total: ${money(state.pendingAssistant.total_amount)}. Nothing is placed until you approve.`}</div><button type="button" data-action="confirm-assistant">${state.assistantNeedsSecondApproval ? "Approve high-value order" : "Confirm order"}</button></div>` : "";
    return `
      <div class="page-heading"><div><h2>Tell the Genie what you’re craving</h2><p>Ask for recommendations or request a cart update. The assistant will never place an order without your approval.</p></div></div>
      <section class="panel chat-panel">
        <div class="chat-header"><strong>Genie assistant</strong><p>Diet, allergens, budget, and order confirmations are checked by the server.</p></div>
        <div class="chat-messages" id="chat-messages">${bubbles || '<div class="chat-bubble assistant">Hi! Tell me what you’d like to eat, your budget, or dietary needs.</div>'}</div>
        ${approval}
        <div class="prompt-list" aria-label="Example requests">${["Vegetarian dinner under ₹350", "Jain-friendly and mild", "No peanuts, under ₹500"].map(prompt => `<button type="button" class="prompt-chip" data-action="use-prompt" data-prompt="${escapeHtml(prompt)}">${escapeHtml(prompt)}</button>`).join("")}</div>
        <form class="composer" data-form="chat"><input name="text" required autocomplete="off" placeholder="Ask for a dish, share your budget, or mention an allergen"><button type="submit">Send</button></form>
      </section>`;
  }

  async function showPage(path) {
    if (path === "/dashboard") return dashboardPage();
    if (path === "/restaurants") return restaurantsPage();
    if (path.startsWith("/restaurants/")) return restaurantPage(decodeURIComponent(path.slice("/restaurants/".length)));
    if (path === "/cart") return cartPage();
    if (path === "/orders") return ordersPage();
    if (path.startsWith("/orders/")) return orderPage(decodeURIComponent(path.slice("/orders/".length)));
    if (path === "/profile") return profilePage();
    if (path === "/preferences") return preferencesPage();
    if (path === "/weather") return weatherPage();
    if (path === "/assistant") return chatPage();
    location.hash = "#/dashboard";
    return "";
  }

  let routeVersion = 0;
  async function route() {
    const path = routePath();
    if (!state.token && path !== "/login" && path !== "/register") {
      location.hash = "#/login";
      return;
    }
    if (state.token && (path === "/login" || path === "/register")) {
      location.hash = "#/dashboard";
      return;
    }
    if (!state.token) {
      renderAuth(path === "/register" ? "register" : "login");
      return;
    }

    const version = ++routeVersion;
    try {
      if (!state.profile) state.profile = await api("/api/v1/auth/me");
      if (version !== routeVersion) return;
      renderShell(path);
      const content = await showPage(path);
      if (version !== routeVersion) return;
      const target = document.querySelector("#page-content");
      if (target) target.innerHTML = content;
    } catch (error) {
      if (version !== routeVersion) return;
      if (error.status === 401) {
        setToken("");
        state.profile = null;
        state.cartCount = 0;
        location.hash = "#/login";
        return;
      }
      renderShell(path, pageError(error));
    }
  }

  async function submitAuth(form, mode) {
    const values = new FormData(form);
    const payload = Object.fromEntries(values.entries());
    if (mode === "register") {
      payload.allergens = String(payload.allergens || "").split(",").map(value => value.trim()).filter(Boolean);
      payload.budget = payload.budget ? Number(payload.budget) : null;
    }
    const target = document.querySelector("#auth-notice");
    const button = form.querySelector('button[type="submit"]');
    button.disabled = true;
    try {
      const result = await api(`/api/v1/auth/${mode}`, {method: "POST", body: JSON.stringify(payload)});
      setToken(result.access_token);
      state.profile = null;
      location.hash = "#/dashboard";
    } catch (error) {
      if (target) {
        target.hidden = false;
        target.textContent = error.message;
      }
    } finally {
      button.disabled = false;
    }
  }

  async function prepareCheckout() {
    notify("");
    const button = document.querySelector('[data-action="prepare-checkout"]');
    if (button) button.disabled = true;
    try {
      const address = document.querySelector("#checkout-address")?.value.trim();
      state.pendingCheckout = await api("/api/v1/orders/prepare-confirmation", {
        method: "POST", body: JSON.stringify({delivery_address: address || null}),
      });
      state.pendingCheckout.highValueStep = false;
      route();
    } catch (error) {
      notify(error.message, "error");
    } finally {
      if (button) button.disabled = false;
    }
  }

  async function approveCheckout() {
    const pending = state.pendingCheckout;
    if (!pending) return;
    const button = document.querySelector('[data-action="confirm-checkout"]');
    if (button) button.disabled = true;
    try {
      const order = await api("/api/v1/orders/confirm", {
        method: "POST",
        body: JSON.stringify({
          confirmation_id: pending.confirmation_id,
          user_confirmed: true,
          high_value_confirmed: Boolean(pending.highValueStep),
        }),
      });
      state.pendingCheckout = null;
      state.cartCount = 0;
      location.hash = `#/orders/${encodeURIComponent(order.order_id)}`;
    } catch (error) {
      if (error.status === 428 && error.body?.detail?.code === "HIGH_VALUE_CONFIRMATION_REQUIRED" && !pending.highValueStep) {
        pending.highValueStep = true;
        route();
        return;
      }
      notify(error.message, "error");
      if (button) button.disabled = false;
    }
  }

  async function sendChat(text) {
    state.chat.push({role: "user", text});
    state.chat.push({role: "assistant", text: "Thinking…"});
    state.pendingAssistant = null;
    state.assistantNeedsSecondApproval = false;
    route();
    try {
      const response = await fetch("/api/v1/agent/chat/stream", {
        method: "POST",
        headers: {"Content-Type": "application/json", "Authorization": `Bearer ${state.token}`},
        body: JSON.stringify({text}),
      });
      const contentType = response.headers.get("content-type") || "";
      if (!response.ok) {
        const body = contentType.includes("json") ? await response.json() : {detail: await response.text()};
        throw new ApiError(apiErrorText(body), response.status, body);
      }
      const reader = response.body.getReader();
      const decoder = new TextDecoder();
      let buffer = "";
      let result = null;
      while (true) {
        const {value, done} = await reader.read();
        if (done) break;
        buffer += decoder.decode(value, {stream: true});
        let boundary;
        while ((boundary = buffer.indexOf("\n\n")) !== -1) {
          const block = buffer.slice(0, boundary);
          buffer = buffer.slice(boundary + 2);
          const eventName = block.split("\n").find(line => line.startsWith("event: "))?.slice(7);
          const dataLine = block.split("\n").find(line => line.startsWith("data: "));
          if (eventName === "result" && dataLine) result = JSON.parse(dataLine.slice(6));
        }
      }
      if (!result) throw new Error("The assistant stream ended without a final response.");
      state.chat[state.chat.length - 1] = {role: "assistant", text: result.reply || "I couldn't find a suitable match.", trace: result.trace || []};
      if (result.confirmation?.confirmation_id) state.pendingAssistant = result.confirmation;
      route();
    } catch (error) {
      state.chat[state.chat.length - 1] = {role: "assistant", text: `Request failed: ${error.message}`};
      route();
    }
  }

  async function approveAssistant() {
    if (!state.pendingAssistant) return;
    try {
      const order = await api("/api/v1/orders/confirm", {
        method: "POST",
        body: JSON.stringify({
          confirmation_id: state.pendingAssistant.confirmation_id,
          user_confirmed: true,
          high_value_confirmed: state.assistantNeedsSecondApproval,
        }),
      });
      state.chat.push({role: "assistant", text: `Order ${order.order_id} placed. Current status: ${order.status}.`});
      state.pendingAssistant = null;
      state.assistantNeedsSecondApproval = false;
      location.hash = `#/orders/${encodeURIComponent(order.order_id)}`;
    } catch (error) {
      if (error.status === 428 && error.body?.detail?.code === "HIGH_VALUE_CONFIRMATION_REQUIRED" && !state.assistantNeedsSecondApproval) {
        state.assistantNeedsSecondApproval = true;
        route();
      } else {
        state.chat.push({role: "assistant", text: `Could not confirm the order: ${error.message}`});
        route();
      }
    }
  }

  async function trackOrder(id, button) {
    const live = document.querySelector("#live-status");
    if (button) button.disabled = true;
    try {
      const response = await fetch(`/api/v1/orders/${encodeURIComponent(id)}/stream`, {
        headers: {"Authorization": `Bearer ${state.token}`},
      });
      if (!response.ok || !response.body) {
        const body = await response.json().catch(() => ({}));
        throw new ApiError(apiErrorText(body), response.status, body);
      }
      const reader = response.body.getReader();
      const decoder = new TextDecoder();
      let buffer = "";
      while (true) {
        const {value, done} = await reader.read();
        if (done) break;
        buffer += decoder.decode(value, {stream: true});
        let boundary;
        while ((boundary = buffer.indexOf("\n\n")) !== -1) {
          const block = buffer.slice(0, boundary);
          buffer = buffer.slice(boundary + 2);
          const dataLine = block.split("\n").find(line => line.startsWith("data: "));
          if (!dataLine) continue;
          const event = JSON.parse(dataLine.slice(6));
          if (live) {
            live.hidden = false;
            live.textContent = `Live update: order ${event.order_id} is ${event.status}.`;
            live.className = "notice success";
          }
        }
      }
      route();
    } catch (error) {
      if (live) {
        live.hidden = false;
        live.textContent = error.message;
        live.className = "notice error";
      }
    } finally {
      if (button) button.disabled = false;
    }
  }

  app.addEventListener("submit", async event => {
    const form = event.target.closest("form[data-form]");
    if (!form) return;
    event.preventDefault();
    const kind = form.dataset.form;
    if (kind === "login" || kind === "register") return submitAuth(form, kind);
    if (kind === "restaurant-search") {
      const values = new FormData(form);
      const query = new URLSearchParams();
      for (const key of ["query", "city", "cuisine", "is_open"]) {
        const value = String(values.get(key) || "").trim();
        if (value) query.set(key, value);
      }
      location.hash = `#/restaurants${query.size ? `?${query}` : ""}`;
      return;
    }
    if (kind === "menu-filter") {
      const values = new FormData(form);
      const query = new URLSearchParams();
      for (const key of ["veg_type", "jain_friendly", "max_price", "max_spice", "max_prep_minutes"]) {
        const value = String(values.get(key) || "").trim();
        if (value) query.set(key, value);
      }
      const allergens = String(values.get("exclude_allergens") || "").split(",").map(item => item.trim()).filter(Boolean);
      if (allergens.length) query.set("exclude_allergens", allergens.join(","));
      location.hash = `${location.hash.split("?")[0]}${query.size ? `?${query}` : ""}`;
      return;
    }
    if (kind === "quantity") {
      const quantity = Number(new FormData(form).get("quantity"));
      try {
        await api(`/api/v1/cart/items/${encodeURIComponent(form.dataset.dishId)}`, {method: "PATCH", body: JSON.stringify({quantity})});
        route();
      } catch (error) { notify(error.message, "error"); }
      return;
    }
    if (kind === "profile") {
      const address = String(new FormData(form).get("address") || "").trim();
      try {
        await api("/api/v1/auth/profile", {method: "PATCH", body: JSON.stringify({address})});
        state.profile = await api("/api/v1/auth/me");
        route();
      } catch (error) { notify(error.message, "error"); }
      return;
    }
    if (kind === "chat") {
      const text = String(new FormData(form).get("text") || "").trim();
      if (text) await sendChat(text);
    }
  });

  app.addEventListener("click", async event => {
    const button = event.target.closest("[data-action]");
    if (!button) return;
    const action = button.dataset.action;
    if (action === "logout") {
      setToken("");
      state.profile = null;
      state.pendingCheckout = null;
      state.chat = [];
      location.hash = "#/login";
    } else if (action === "reload-page") {
      route();
    } else if (action === "add-dish") {
      button.disabled = true;
      try {
        const cart = await api("/api/v1/cart/items", {method: "POST", body: JSON.stringify({dish_id: button.dataset.dishId, quantity: 1})});
        setCartCount(cart);
        notify("Added to your cart.", "success");
      } catch (error) { notify(error.message, "error"); }
      finally { button.disabled = false; }
    } else if (action === "remove-item") {
      try { await api(`/api/v1/cart/items/${encodeURIComponent(button.dataset.dishId)}`, {method: "DELETE"}); state.pendingCheckout = null; route(); }
      catch (error) { notify(error.message, "error"); }
    } else if (action === "clear-cart") {
      try { await api("/api/v1/cart", {method: "DELETE"}); state.pendingCheckout = null; route(); }
      catch (error) { notify(error.message, "error"); }
    } else if (action === "prepare-checkout") {
      await prepareCheckout();
    } else if (action === "confirm-checkout") {
      await approveCheckout();
    } else if (action === "cancel-checkout") {
      state.pendingCheckout = null;
      route();
    } else if (action === "confirm-assistant") {
      await approveAssistant();
    } else if (action === "track-order") {
      await trackOrder(button.dataset.orderId, button);
    } else if (action === "quick-cuisine") {
      const cuisine = document.querySelector("#restaurant-cuisine");
      const form = document.querySelector('form[data-form="restaurant-search"]');
      if (cuisine && form) {
        cuisine.value = button.dataset.cuisine || "";
        form.requestSubmit();
      }
    } else if (action === "quick-open") {
      const open = document.querySelector("#open-filter");
      const form = document.querySelector('form[data-form="restaurant-search"]');
      if (open && form) {
        open.value = open.value === "true" ? "" : "true";
        form.requestSubmit();
      }
    } else if (action === "clear-restaurant-filters") {
      location.hash = "#/restaurants";
    } else if (action === "clear-menu-filters") {
      location.hash = location.hash.split("?")[0];
    } else if (action === "order-filter") {
      const status = button.dataset.status || "";
      location.hash = `#/orders${status ? `?status=${encodeURIComponent(status)}` : ""}`;
    } else if (action === "use-prompt") {
      const input = document.querySelector('form[data-form="chat"] input[name="text"]');
      if (input) {
        input.value = button.dataset.prompt || "";
        input.focus();
      }
    }
  });

  window.addEventListener("hashchange", route);
  if (!location.hash) location.hash = state.token ? "#/dashboard" : "#/login";
  else route();
})();

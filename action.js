document.addEventListener("DOMContentLoaded", function () {
    const $ = id => document.getElementById(id);

    const transactionForm = $("transactionForm");
    const budgetForm = $("budgetForm");
    const recurringForm = $("recurringForm");
    const transactionModal = $("transactionModal");
    const authModal = $("authModal");
    const authForm = $("authForm");

    let currentUser = null;
    let transactions = [];
    let budgets = [];
    let recurringRules = [];
    let editingTransactionId = null;
    let editingBudgetId = null;
    let authMode = "login";
    let searchTimer = null;

    const categoryColors = [
        "#5145e5", "#159b69", "#e9a33a", "#e34e61",
        "#2899cf", "#a65bd1", "#16a6a1", "#8b91a5",
        "#d16d9e", "#718096"
    ];

    const isFileProtocol = window.location.protocol === "file:";
    const API_BASE = isFileProtocol ? "http://127.0.0.1:8000" : "";

    if (isFileProtocol && $("fileOriginBanner")) {
        $("fileOriginBanner").classList.remove("hidden");
    }

    function localDateString() {
        const d = new Date();
        return `${d.getFullYear()}-${String(d.getMonth() + 1).padStart(2, "0")}-${String(d.getDate()).padStart(2, "0")}`;
    }

    function currentMonth() {
        return localDateString().slice(0, 7);
    }

    function formatMoney(value) {
        return Number(value || 0).toLocaleString("en-IN", {
            style: "currency",
            currency: "INR",
            maximumFractionDigits: 2
        });
    }

    function showNotice(title, message, variant = "info", durationMs = 4500) {
        const container = $("toastContainer");
        const toast = document.createElement("div");
        toast.className = `toast ${variant}`;

        const heading = document.createElement("strong");
        heading.textContent = title;

        const body = document.createElement("span");
        body.textContent = message;

        toast.append(heading, body);
        container.appendChild(toast);

        setTimeout(() => toast.remove(), durationMs);
    }

    async function apiRequest(url, options = {}) {
        const config = {
            credentials: isFileProtocol ? "omit" : "same-origin",
            headers: {
                "Content-Type": "application/json",
                ...(options.headers || {})
            },
            ...options
        };

        let response;
        try {
            response = await fetch(`${API_BASE}${url}`, config);
        } catch (err) {
            if (isFileProtocol) {
                throw new Error("Server unreachable. Run 'python3 app.py' and open http://127.0.0.1:8000.");
            }
            throw err;
        }

        const contentType = response.headers.get("Content-Type") || "";
        const data = contentType.includes("application/json")
            ? await response.json()
            : null;

        if (!response.ok) {
            throw new Error((data && data.error) || `Request failed (${response.status})`);
        }

        return data;
    }

    // Move any old localStorage entries into the database once.
    async function migrateLocalData() {
        if (localStorage.getItem("fintrack_migrated_v1") === "1") return;

        let legacyTransactions = [];
        let legacyBudgets = [];
        try {
            legacyTransactions = JSON.parse(localStorage.getItem("transactions") || "[]");
            legacyBudgets = JSON.parse(localStorage.getItem("categoryBudgets") || "[]");
        } catch {
            localStorage.setItem("fintrack_migrated_v1", "1");
            return;
        }

        const hasTx = Array.isArray(legacyTransactions) && legacyTransactions.length > 0;
        const hasBudgets = Array.isArray(legacyBudgets) && legacyBudgets.length > 0;
        if (!hasTx && !hasBudgets) {
            localStorage.setItem("fintrack_migrated_v1", "1");
            return;
        }

        try {
            const res = await apiRequest("/api/import", {
                method: "POST",
                body: JSON.stringify({
                    transactions: hasTx ? legacyTransactions : [],
                    budgets: hasBudgets ? legacyBudgets : []
                })
            });
            localStorage.setItem("fintrack_migrated_v1", "1");
            if (res.importedTransactions > 0 || res.importedBudgets > 0) {
                showNotice(
                    "Saved data imported",
                    `Moved ${res.importedTransactions} transactions and ${res.importedBudgets} budgets to your database.`,
                    "success"
                );
            }
        } catch {
            // Leave migration flag unset so it retries once the server is reachable.
        }
    }

    $("date").value = localDateString();
    $("recurringNextDate").value = localDateString();
    $("todayDate").textContent = new Date().toLocaleDateString("en-IN", {
        day: "numeric",
        month: "short",
        year: "numeric"
    });
    $("monthFilter").value = currentMonth();

    function renderAccountCard() {
        if (!currentUser || currentUser.isDefaultWorkspace) {
            $("accountName").textContent = "Guest";
            $("accountMeta").textContent = "Not signed in";
            $("authActionBtn").textContent = "Sign in";
        } else {
            $("accountName").textContent = currentUser.name;
            $("accountMeta").textContent = currentUser.email || "";
            $("authActionBtn").textContent = "Sign out";
        }
    }

    function setAuthMode(mode) {
        authMode = mode;
        const isRegister = mode === "register";
        $("tabLogin").classList.toggle("active", !isRegister);
        $("tabRegister").classList.toggle("active", isRegister);
        $("authNameGroup").classList.toggle("hidden", !isRegister);
        $("authName").required = isRegister;
        $("authModalTitle").textContent = isRegister ? "Create account" : "Sign in";
        $("authSubmitBtn").textContent = isRegister ? "Create account" : "Sign in";
        $("authError").classList.add("hidden");
        $("authError").textContent = "";
    }

    $("authActionBtn").addEventListener("click", async function () {
        if (currentUser && !currentUser.isDefaultWorkspace) {
            try {
                const res = await apiRequest("/api/auth/logout", { method: "POST" });
                currentUser = res.user;
                await refreshApp();
            } catch (err) {
                showNotice("Sign out failed", err.message, "danger");
            }
            return;
        }

        authForm.reset();
        setAuthMode("login");
        authModal.classList.add("show");
        $("authEmail").focus();
    });

    $("closeAuthModal").addEventListener("click", () => authModal.classList.remove("show"));
    authModal.addEventListener("click", event => {
        if (event.target === authModal) authModal.classList.remove("show");
    });

    $("tabLogin").addEventListener("click", () => setAuthMode("login"));
    $("tabRegister").addEventListener("click", () => setAuthMode("register"));

    authForm.addEventListener("submit", async function (event) {
        event.preventDefault();
        $("authError").classList.add("hidden");

        const payload = {
            email: $("authEmail").value.trim(),
            password: $("authPassword").value
        };
        if (authMode === "register") {
            payload.name = $("authName").value.trim();
        }

        const endpoint = authMode === "register" ? "/api/auth/register" : "/api/auth/login";
        try {
            const res = await apiRequest(endpoint, {
                method: "POST",
                body: JSON.stringify(payload)
            });
            currentUser = res.user;
            authModal.classList.remove("show");
            authForm.reset();
            await refreshApp();
        } catch (err) {
            $("authError").textContent = err.message;
            $("authError").classList.remove("hidden");
        }
    });

    function openAddTransactionModal() {
        editingTransactionId = null;
        transactionForm.reset();
        $("date").value = localDateString();
        $("type").value = "expense";
        $("transactionModalTitle").textContent = "Add Transaction";
        $("transactionModalSubtitle").textContent = "Enter your income or expense details.";
        $("transactionSubmitBtn").textContent = "Save Transaction";
        transactionModal.classList.add("show");
        $("description").focus();
    }

    function openEditTransactionModal(tx) {
        editingTransactionId = tx.id;
        $("description").value = tx.description;
        $("amount").value = tx.amount;
        $("category").value = tx.category;
        $("type").value = tx.type;
        $("date").value = tx.date;
        $("notes").value = tx.notes || "";
        $("transactionModalTitle").textContent = "Edit Transaction";
        $("transactionModalSubtitle").textContent = "Update the transaction details.";
        $("transactionSubmitBtn").textContent = "Update Transaction";
        transactionModal.classList.add("show");
        $("description").focus();
    }

    $("openTransaction").addEventListener("click", openAddTransactionModal);
    $("closeModal").addEventListener("click", () => {
        transactionModal.classList.remove("show");
        editingTransactionId = null;
    });
    transactionModal.addEventListener("click", event => {
        if (event.target === transactionModal) {
            transactionModal.classList.remove("show");
            editingTransactionId = null;
        }
    });

    document.addEventListener("keydown", event => {
        if (event.key !== "Escape") return;
        transactionModal.classList.remove("show");
        authModal.classList.remove("show");
        editingTransactionId = null;
    });

    function renderSummary(summary) {
        $("balance").textContent = formatMoney(summary.balance);
        $("income").textContent = formatMoney(summary.totalIncome);
        $("expenses").textContent = formatMoney(summary.totalExpenses);
        $("monthlySpent").textContent = formatMoney(summary.monthlySpent);
    }

    function renderTrendChart(trend) {
        const container = $("cashflowTrend");
        container.innerHTML = "";

        if (!trend || trend.length === 0) {
            return;
        }

        const maxVal = Math.max(
            1,
            ...trend.map(item => Math.max(Number(item.income || 0), Number(item.expenses || 0)))
        );

        trend.forEach(item => {
            const col = document.createElement("div");
            col.className = "trend-col";

            const bars = document.createElement("div");
            bars.className = "trend-bars";

            const incBar = document.createElement("div");
            incBar.className = "trend-bar income";
            incBar.style.height = `${Math.max(3, Math.round((item.income / maxVal) * 116))}px`;
            incBar.title = `${item.label} Income: ${formatMoney(item.income)}`;

            const expBar = document.createElement("div");
            expBar.className = "trend-bar expense";
            expBar.style.height = `${Math.max(3, Math.round((item.expenses / maxVal) * 116))}px`;
            expBar.title = `${item.label} Expenses: ${formatMoney(item.expenses)}`;

            bars.append(incBar, expBar);

            const label = document.createElement("span");
            label.className = "trend-label";
            label.textContent = item.label;

            col.append(bars, label);
            container.appendChild(col);
        });
    }

    function renderAnalytics(analytics) {
        $("categoryTotal").textContent = formatMoney(analytics.totalSpending);
        $("analyticsIncome").textContent = formatMoney(analytics.monthlyIncome || 0);
        $("analyticsSavings").textContent = formatMoney(analytics.netSavings || 0);
        $("analyticsSavings").className =
            Number(analytics.netSavings || 0) >= 0 ? "income-text" : "expense-text";
        $("analyticsSavingsRate").textContent =
            analytics.savingsRate !== null && analytics.savingsRate !== undefined
                ? `${analytics.savingsRate}%`
                : "—";

        const delta = $("spendingDelta");
        if (analytics.changePercent !== null && analytics.changePercent !== undefined) {
            const sign = analytics.changePercent > 0 ? "+" : "";
            delta.textContent = `${sign}${analytics.changePercent}% vs prev month`;
            delta.className = `delta-badge ${analytics.changePercent > 0 ? "up" : "down"}`;
            delta.classList.remove("hidden");
        } else {
            delta.classList.add("hidden");
        }

        renderTrendChart(analytics.trend || []);

        const breakdown = $("categoryBreakdown");
        breakdown.innerHTML = "";

        const categories = analytics.categories || [];
        if (categories.length === 0) {
            const message = document.createElement("p");
            message.className = "no-data";
            message.textContent = "No expenses recorded for this month.";
            breakdown.appendChild(message);
            return;
        }

        categories.forEach((category, index) => {
            const color = categoryColors[index % categoryColors.length];

            const wrapper = document.createElement("div");
            wrapper.className = "category-item-btn";
            wrapper.title = `Filter transactions by ${category.name}`;
            wrapper.addEventListener("click", () => {
                $("categoryFilter").value = category.name;
                $("txMonthFilter").value = analytics.month || "";
                updateClearFiltersVisibility();
                fetchFilteredTransactions().catch(err =>
                    showNotice("Filter failed", err.message, "danger")
                );
                $("transactions").scrollIntoView({ behavior: "smooth" });
            });

            const row = document.createElement("div");
            row.className = "category-row";

            const info = document.createElement("div");
            info.className = "category-info";

            const dot = document.createElement("span");
            dot.className = "category-dot";
            dot.style.backgroundColor = color;

            const name = document.createElement("span");
            name.textContent = category.name;
            info.append(dot, name);

            const values = document.createElement("div");
            values.className = "category-values";

            const amount = document.createElement("strong");
            amount.textContent = formatMoney(category.amount);

            const percent = document.createElement("small");
            percent.textContent = `${Number(category.percentage).toFixed(1)}% · ${category.transactionCount} tx`;

            values.append(amount, percent);
            row.append(info, values);

            const progress = document.createElement("div");
            progress.className = "analytics-progress";

            const fill = document.createElement("div");
            fill.className = "analytics-progress-fill";
            fill.style.width = `${Math.min(Number(category.percentage), 100)}%`;
            fill.style.backgroundColor = color;

            progress.appendChild(fill);
            wrapper.append(row, progress);
            breakdown.appendChild(wrapper);
        });
    }

    $("monthFilter").addEventListener("change", async function () {
        try {
            const month = $("monthFilter").value || currentMonth();
            const analytics = await apiRequest(`/api/analytics?month=${encodeURIComponent(month)}`);
            renderAnalytics(analytics);
        } catch (err) {
            showNotice("Could not load analytics", err.message, "danger");
        }
    });

    function handleBudgetAlert(alertInfo) {
        if (!alertInfo) return;

        if (alertInfo.level === "exceeded") {
            showNotice(
                "Budget exceeded",
                `${alertInfo.category}: ${formatMoney(alertInfo.spent)} spent of ${formatMoney(alertInfo.limit)} (over by ${formatMoney(alertInfo.exceededBy)}).`,
                "danger",
                6500
            );
        } else if (alertInfo.level === "limit") {
            showNotice(
                "Budget limit reached",
                `Reached 100% of your ${alertInfo.category} budget (${formatMoney(alertInfo.limit)}).`,
                "warning",
                5500
            );
        } else if (alertInfo.level === "warning") {
            showNotice(
                "Budget warning",
                `${Math.round(alertInfo.percent)}% of ${alertInfo.category} budget used (${formatMoney(alertInfo.remaining)} left).`,
                "warning",
                5500
            );
        }
    }

    transactionForm.addEventListener("submit", async function (event) {
        event.preventDefault();

        const payload = {
            description: $("description").value.trim(),
            amount: Number($("amount").value),
            category: $("category").value.trim(),
            type: $("type").value,
            date: $("date").value,
            notes: $("notes").value.trim()
        };

        if (!payload.description || !payload.category || !payload.date || !Number.isFinite(payload.amount) || payload.amount <= 0) {
            showNotice("Check inputs", "Please enter valid transaction details.", "danger");
            return;
        }

        try {
            const isEditing = editingTransactionId !== null;
            const url = isEditing ? `/api/transactions/${editingTransactionId}` : "/api/transactions";
            const result = await apiRequest(url, {
                method: isEditing ? "PUT" : "POST",
                body: JSON.stringify(payload)
            });

            transactionForm.reset();
            $("date").value = localDateString();
            editingTransactionId = null;
            transactionModal.classList.remove("show");

            handleBudgetAlert(result.budgetAlert);
            await refreshApp();
        } catch (err) {
            showNotice("Could not save transaction", err.message, "danger");
        }
    });

    function renderCategoryFilter(categories) {
        const select = $("categoryFilter");
        const previous = select.value;
        select.innerHTML = '<option value="">All Categories</option>';

        (categories || []).forEach(cat => {
            const opt = document.createElement("option");
            opt.value = cat;
            opt.textContent = cat;
            select.appendChild(opt);
        });

        if (previous && (categories || []).includes(previous)) {
            select.value = previous;
        }
    }

    function updateClearFiltersVisibility() {
        const active = Boolean(
            $("searchInput").value.trim() ||
            $("categoryFilter").value ||
            $("typeFilter").value ||
            $("txMonthFilter").value
        );
        $("clearFiltersBtn").classList.toggle("hidden", !active);
    }

    function renderTransactions(items) {
        transactions = items;
        const tbody = $("transactionList");
        tbody.innerHTML = "";

        if (transactions.length === 0) {
            const row = document.createElement("tr");
            const cell = document.createElement("td");
            cell.colSpan = 6;
            cell.className = "empty-message";
            cell.textContent = "No transactions found.";
            row.appendChild(cell);
            tbody.appendChild(row);
            return;
        }

        transactions.forEach(t => {
            const row = document.createElement("tr");

            const description = document.createElement("td");
            description.textContent = t.description;
            if (t.notes) {
                const notes = document.createElement("small");
                notes.className = "notes-subtext";
                notes.textContent = t.notes;
                description.appendChild(notes);
            }

            const category = document.createElement("td");
            category.textContent = t.category;

            const date = document.createElement("td");
            date.textContent = t.date;

            const type = document.createElement("td");
            const tag = document.createElement("span");
            tag.className = "type-tag " + (t.type === "expense" ? "expense" : "");
            tag.textContent = t.type === "income" ? "Income" : "Expense";
            type.appendChild(tag);

            const amount = document.createElement("td");
            amount.textContent = (t.type === "income" ? "+" : "-") + formatMoney(t.amount);
            amount.className = t.type === "income" ? "income-text" : "expense-text";

            const action = document.createElement("td");
            const actionGroup = document.createElement("div");
            actionGroup.className = "tx-actions";

            const editButton = document.createElement("button");
            editButton.textContent = "Edit";
            editButton.className = "edit-btn";
            editButton.addEventListener("click", () => openEditTransactionModal(t));

            const deleteButton = document.createElement("button");
            deleteButton.textContent = "Delete";
            deleteButton.className = "delete-btn";
            deleteButton.addEventListener("click", () => deleteTransaction(t.id));

            actionGroup.append(editButton, deleteButton);
            action.appendChild(actionGroup);

            row.append(description, category, date, type, amount, action);
            tbody.appendChild(row);
        });
    }

    async function deleteTransaction(id) {
        if (!confirm("Delete this transaction?")) return;
        try {
            await apiRequest(`/api/transactions/${id}`, { method: "DELETE" });
            await refreshApp();
        } catch (err) {
            showNotice("Could not delete transaction", err.message, "danger");
        }
    }

    function currentTxFilterParams() {
        const params = new URLSearchParams();
        const q = $("searchInput").value.trim();
        const cat = $("categoryFilter").value;
        const type = $("typeFilter").value;
        const month = $("txMonthFilter").value;
        if (q) params.set("q", q);
        if (cat) params.set("category", cat);
        if (type) params.set("type", type);
        if (month) params.set("month", month);
        return params;
    }

    async function fetchFilteredTransactions() {
        updateClearFiltersVisibility();
        const qs = currentTxFilterParams().toString();
        const data = await apiRequest(`/api/transactions${qs ? "?" + qs : ""}`);
        renderTransactions(data.transactions || []);
    }

    $("searchInput").addEventListener("input", function () {
        clearTimeout(searchTimer);
        searchTimer = setTimeout(() => {
            fetchFilteredTransactions().catch(err =>
                showNotice("Search failed", err.message, "danger")
            );
        }, 180);
    });

    $("categoryFilter").addEventListener("change", () => {
        fetchFilteredTransactions().catch(err =>
            showNotice("Filter failed", err.message, "danger")
        );
    });

    $("typeFilter").addEventListener("change", () => {
        fetchFilteredTransactions().catch(err =>
            showNotice("Filter failed", err.message, "danger")
        );
    });

    $("txMonthFilter").addEventListener("change", () => {
        fetchFilteredTransactions().catch(err =>
            showNotice("Filter failed", err.message, "danger")
        );
    });

    $("clearFiltersBtn").addEventListener("click", () => {
        $("searchInput").value = "";
        $("categoryFilter").value = "";
        $("typeFilter").value = "";
        $("txMonthFilter").value = "";
        fetchFilteredTransactions().catch(err =>
            showNotice("Filter failed", err.message, "danger")
        );
    });

    budgetForm.addEventListener("submit", async function (event) {
        event.preventDefault();

        const category = $("budgetCategory").value.trim();
        const amount = Number($("budgetAmount").value);

        if (!category || !Number.isFinite(amount) || amount <= 0) {
            showNotice("Check inputs", "Enter a valid category and budget amount.", "danger");
            return;
        }

        try {
            const isEditing = editingBudgetId !== null;
            const url = isEditing ? `/api/budgets/${editingBudgetId}` : "/api/budgets";
            await apiRequest(url, {
                method: isEditing ? "PUT" : "POST",
                body: JSON.stringify({ category, amount })
            });
            resetBudgetForm();
            await refreshApp();
        } catch (err) {
            showNotice("Could not save budget", err.message, "danger");
        }
    });

    function resetBudgetForm() {
        budgetForm.reset();
        editingBudgetId = null;
        $("budgetSubmit").textContent = "Set Budget";
        $("cancelBudget").classList.add("hidden");
    }

    $("cancelBudget").addEventListener("click", resetBudgetForm);

    function editBudget(budget) {
        editingBudgetId = budget.id;
        $("budgetCategory").value = budget.category;
        $("budgetAmount").value = budget.amount;
        $("budgetSubmit").textContent = "Update Budget";
        $("cancelBudget").classList.remove("hidden");
        $("budgetCategory").focus();
    }

    async function deleteBudget(id) {
        if (!confirm("Delete this category budget?")) return;
        try {
            await apiRequest(`/api/budgets/${id}`, { method: "DELETE" });
            if (editingBudgetId === id) resetBudgetForm();
            await refreshApp();
        } catch (err) {
            showNotice("Could not delete budget", err.message, "danger");
        }
    }

    function renderBudgets(items) {
        budgets = items;
        const container = $("budgetList");
        const pill = $("budgetOverviewPill");
        container.innerHTML = "";

        if (budgets.length === 0) {
            pill.classList.add("hidden");
            const message = document.createElement("p");
            message.className = "no-data";
            message.textContent = "No budgets added yet. Set your first category budget above.";
            container.appendChild(message);
            return;
        }

        const totalLimit = budgets.reduce((s, b) => s + Number(b.amount || 0), 0);
        const totalSpent = budgets.reduce((s, b) => s + Number(b.spent || 0), 0);
        pill.textContent = `${formatMoney(totalSpent)} / ${formatMoney(totalLimit)} budgeted spent`;
        pill.classList.remove("hidden");

        budgets.forEach(b => {
            const percent = Number(b.percent || 0);
            const width = Math.min(percent, 100);

            let statusClass = "status-safe";
            let progressClass = "";
            if (b.status === "danger") {
                statusClass = "status-danger";
                progressClass = "danger";
            } else if (b.status === "warning") {
                statusClass = "status-warning";
                progressClass = "warning";
            }

            const remaining = Number(b.remaining);

            const card = document.createElement("div");
            card.className = "budget-card";

            const top = document.createElement("div");
            top.className = "budget-top";

            const title = document.createElement("h3");
            title.textContent = b.category;

            const amounts = document.createElement("span");
            amounts.textContent = `${formatMoney(b.spent)} / ${formatMoney(b.amount)}`;
            top.append(title, amounts);

            const track = document.createElement("div");
            track.className = "progress-track";

            const fill = document.createElement("div");
            fill.className = `progress-fill ${progressClass}`.trim();
            fill.style.width = `${width}%`;
            track.appendChild(fill);

            const bottom = document.createElement("div");
            bottom.className = "budget-bottom";

            const remainingLabel = document.createElement("span");
            remainingLabel.textContent = remaining >= 0
                ? `${formatMoney(remaining)} remaining`
                : `${formatMoney(Math.abs(remaining))} over budget`;

            const statusLabel = document.createElement("span");
            statusLabel.className = statusClass;
            statusLabel.textContent = `${Math.round(percent)}% · ${b.statusLabel}`;

            bottom.append(remainingLabel, statusLabel);

            const actions = document.createElement("div");
            actions.className = "budget-actions";

            const edit = document.createElement("button");
            edit.className = "edit-btn";
            edit.textContent = "Edit";
            edit.addEventListener("click", () => editBudget(b));

            const remove = document.createElement("button");
            remove.className = "delete-btn";
            remove.textContent = "Delete";
            remove.addEventListener("click", () => deleteBudget(b.id));

            actions.append(edit, remove);
            card.append(top, track, bottom, actions);
            container.appendChild(card);
        });
    }

    recurringForm.addEventListener("submit", async function (event) {
        event.preventDefault();
        const payload = {
            description: $("recurringDescription").value.trim(),
            amount: Number($("recurringAmount").value),
            category: $("recurringCategory").value.trim(),
            type: $("recurringType").value,
            frequency: $("recurringFrequency").value,
            nextDate: $("recurringNextDate").value
        };

        if (!payload.description || !payload.category || !payload.nextDate || !Number.isFinite(payload.amount) || payload.amount <= 0) {
            showNotice("Check inputs", "Enter valid recurring rule details.", "danger");
            return;
        }

        try {
            await apiRequest("/api/recurring", {
                method: "POST",
                body: JSON.stringify(payload)
            });
            recurringForm.reset();
            $("recurringNextDate").value = localDateString();
            await refreshApp();
        } catch (err) {
            showNotice("Could not add recurring rule", err.message, "danger");
        }
    });

    async function toggleRecurringRule(rule) {
        try {
            await apiRequest(`/api/recurring/${rule.id}`, {
                method: "PUT",
                body: JSON.stringify({ active: !rule.active })
            });
            await refreshApp();
        } catch (err) {
            showNotice("Update failed", err.message, "danger");
        }
    }

    async function deleteRecurringRule(id) {
        if (!confirm("Delete this recurring rule?")) return;
        try {
            await apiRequest(`/api/recurring/${id}`, { method: "DELETE" });
            await refreshApp();
        } catch (err) {
            showNotice("Delete failed", err.message, "danger");
        }
    }

    function renderRecurring(items) {
        recurringRules = items;
        const container = $("recurringList");
        container.innerHTML = "";

        if (recurringRules.length === 0) {
            const message = document.createElement("p");
            message.className = "no-data";
            message.textContent = "No recurring rules yet. Add monthly bills, subscriptions, or salary above.";
            container.appendChild(message);
            return;
        }

        recurringRules.forEach(rule => {
            const card = document.createElement("div");
            card.className = `recurring-card${rule.active ? "" : " paused"}`;

            const meta = document.createElement("div");
            meta.className = "recurring-meta";

            const title = document.createElement("h3");
            title.textContent = rule.description;

            const details = document.createElement("p");
            const freqLabel = rule.frequency === "weekly" ? "Weekly" : "Monthly";
            const statusText = rule.active ? `Next: ${rule.nextDate}` : "Paused";
            details.textContent = `${rule.category} · ${freqLabel} · ${statusText}`;

            meta.append(title, details);

            const right = document.createElement("div");
            right.className = "recurring-right";

            const amount = document.createElement("strong");
            amount.textContent = (rule.type === "income" ? "+" : "-") + formatMoney(rule.amount);
            amount.className = rule.type === "income" ? "income-text" : "expense-text";

            const actions = document.createElement("div");
            actions.className = "recurring-actions";

            const toggleBtn = document.createElement("button");
            toggleBtn.className = "edit-btn";
            toggleBtn.textContent = rule.active ? "Pause" : "Resume";
            toggleBtn.addEventListener("click", () => toggleRecurringRule(rule));

            const delBtn = document.createElement("button");
            delBtn.className = "delete-btn";
            delBtn.textContent = "Delete";
            delBtn.addEventListener("click", () => deleteRecurringRule(rule.id));

            actions.append(toggleBtn, delBtn);
            right.append(amount, actions);
            card.append(meta, right);
            container.appendChild(card);
        });
    }

    $("exportBtn").addEventListener("click", function () {
        if (transactions.length === 0) {
            showNotice("Nothing to export", "Add a transaction first.", "info");
            return;
        }

        const qs = currentTxFilterParams().toString();
        window.location.href = `${API_BASE}/api/transactions/export${qs ? "?" + qs : ""}`;
    });

    document.querySelectorAll(".nav-link").forEach(link => {
        link.addEventListener("click", function () {
            document.querySelectorAll(".nav-link").forEach(item => item.classList.remove("active"));
            this.classList.add("active");
        });
    });

    async function refreshApp() {
        const month = $("monthFilter").value || currentMonth();
        const params = new URLSearchParams({ month });
        const q = $("searchInput").value.trim();
        const cat = $("categoryFilter").value;
        const type = $("typeFilter").value;
        const txMonth = $("txMonthFilter").value;
        if (q) params.set("q", q);
        if (cat) params.set("category", cat);
        if (type) params.set("type", type);
        if (txMonth) params.set("txMonth", txMonth);

        const data = await apiRequest(`/api/dashboard?${params.toString()}`);
        currentUser = data.user;
        renderAccountCard();
        renderSummary(data.summary);
        renderCategoryFilter(data.categories || []);
        updateClearFiltersVisibility();
        renderAnalytics(data.analytics);
        renderBudgets(data.budgets || []);
        renderRecurring(data.recurring || []);
        renderTransactions(data.transactions || []);

        if (data.autoPostedCount > 0) {
            showNotice(
                "Recurring transactions posted",
                `Added ${data.autoPostedCount} scheduled transaction${data.autoPostedCount > 1 ? "s" : ""}.`,
                "info"
            );
        }
    }

    (async function start() {
        try {
            await migrateLocalData();
            await refreshApp();
        } catch (err) {
            showNotice("Connection error", err.message, "danger", 7000);
        }
    })();
});

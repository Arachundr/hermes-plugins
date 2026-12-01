import { Popover, PopoverTrigger, PopoverContent } from "@hermes/plugin-sdk";
/*
 * Бэкенд плагина (plugins/key-switcher/dashboard/plugin_api.py) загружается
 * в процесс гейтвея при его старте. Поэтому ЛЮБАЯ правка plugin_api.py
 * требует полного перезапуска Hermes (закрыть окно и открыть заново):
 * иначе новые маршруты (например /meta) отвечают 404 "Not Found"
 * и плагин показывает ошибку. UI-часть (plugin.js) при этом горячая.
 */
import { jsx, jsxs } from "react/jsx-runtime";
import { useEffect, useState, useCallback } from "react";

function fmtCount(it) {
  if (!it || it.remaining == null || it.limit == null) return "";
  return `${it.remaining}/${it.limit}`;
}

// Достаём понятный текст ошибки из ответа сервера (detail/message/строка).
function errText(e) {
  if (!e) return "";
  if (typeof e === "string") return e;
  const d = e.detail || e.message || (e.body && e.body.detail);
  if (d) return typeof d === "string" ? d : JSON.stringify(d);
  return String(e);
}

function KeyDock({ ctx }) {
  const [{ loading, items, activeId, err }, setState] = useState({
    loading: true,
    items: [],
    activeId: null,
    err: null,
  });
  const [open, setOpen] = useState(false);
  // Поля формы добавления и её служебные сообщения.
  const [newLabel, setNewLabel] = useState("");
  const [newKey, setNewKey] = useState("");
  const [addErr, setAddErr] = useState(null);
  const [notice, setNotice] = useState(null);

  const load = useCallback(async () => {
    try {
      const d = await ctx.rest("/keys", { method: "GET" });
      setState({ loading: false, items: d.items || [], activeId: d.activeId, err: null });
    } catch (e) {
      setState((s) => ({ ...s, loading: false, err: String(e) }));
    }
  }, [ctx]);

  const refresh = useCallback(async () => {
    try {
      const d = await ctx.rest("/meta", { method: "GET" });
      setState({ loading: false, items: d.items || [], activeId: d.activeId, err: null });
      return;
    } catch (e) {
      // Тихий фолбэк: /meta недоступен — пробуем /keys, не трогая err
      try {
        const d = await ctx.rest("/keys", { method: "GET" });
        setState({ loading: false, items: d.items || [], activeId: d.activeId, err: null });
      } catch (e2) {
        return;
      }
    }
  }, [ctx]);

  useEffect(() => {
    load();
    const t = setInterval(refresh, 60000);
    return () => clearInterval(t);
  }, [load, refresh]);

  // Короткое подтверждение гаснет само через пару секунд.
  useEffect(() => {
    if (!notice) return;
    const t = setTimeout(() => setNotice(null), 2500);
    return () => clearTimeout(t);
  }, [notice]);

  const switchKey = async (id) => {
    if (id === activeId) return;
    try {
      const d = await ctx.rest("/switch", { method: "POST", body: { id } });
      setState({ loading: false, items: d.items || [], activeId: d.activeId, err: null });
    } catch (e) {
      setState((s) => ({ ...s, err: String(e) }));
    }
  };

  // Добавляем ключ: при ошибке не теряем введённый текст, показываем её красным.
  const addKey = async () => {
    setAddErr(null);
    setNotice(null);
    try {
      const d = await ctx.rest("/add", { method: "POST", body: { label: newLabel, key: newKey } });
      setState({ loading: false, items: d.items || [], activeId: d.activeId, err: null });
      setNewKey("");
      setNotice("Ключ добавлен");
    } catch (e) {
      setAddErr(errText(e));
    }
  };

  // Удаляем ключ по id; удаление последнего ключа разрешено.
  const removeKey = async (id) => {
    try {
      const d = await ctx.rest("/remove", { method: "POST", body: { id } });
      setState({ loading: false, items: d.items || [], activeId: d.activeId, err: null });
      setNotice("Ключ удалён");
    } catch (e) {
      setState((s) => ({ ...s, err: String(e) }));
    }
  };

  const active = items.find((i) => i.id === activeId);
  const activeZero = active && active.remaining === 0;

  return jsxs("div", {
    style: { display: "flex", alignItems: "center", gap: "4px" },
    children: [
      jsxs(Popover, {
        open,
        onOpenChange: (o) => {
          setOpen(o);
          if (o) refresh();
        },
        children: [
          jsx(PopoverTrigger, {
            asChild: true,
            children: jsx("button", {
              style: {
                height: "22px",
                padding: "0 6px",
                borderRadius: "4px",
                fontSize: "11px",
                background: "transparent",
                color: "inherit",
                border: "1px solid var(--ui-stroke-secondary)",
                cursor: "pointer",
              },
              children: jsxs("span", {
                style: { display: "inline-flex", alignItems: "center", gap: "4px" },
                children: [
                  jsx("span", { children: active?.label || "Ключ" }),
                  jsx("span", {
                    style: {
                      fontSize: "10px",
                      color: activeZero ? "var(--ui-danger)" : "var(--ui-text-tertiary)",
                    },
                    children: fmtCount(active),
                  }),
                ],
              }),
            }),
          }),
          jsx(PopoverContent, {
            side: "top",
            align: "end",
            style: { padding: "4px", minWidth: "180px" },
            children: [
              // Список ключей: клик по строке переключает активный, × удаляет.
              ...items.map((it) =>
                jsxs(
                  "div",
                  {
                    style: {
                      display: "flex",
                      alignItems: "center",
                      borderRadius: "4px",
                      background: it.id === activeId ? "var(--ui-accent)" : "transparent",
                    },
                    children: [
                      jsxs(
                        "button",
                        {
                          onClick: () => switchKey(it.id),
                          style: {
                            display: "flex",
                            alignItems: "center",
                            gap: "6px",
                            flex: 1,
                            minWidth: 0,
                            textAlign: "left",
                            padding: "6px 8px",
                            borderRadius: "4px",
                            fontSize: "12px",
                            background: "transparent",
                            color: it.id === activeId ? "var(--ui-text-primary)" : "inherit",
                            border: "none",
                            cursor: "pointer",
                          },
                          children: [
                            jsx("span", { children: it.id === activeId ? "✓ " : "" }),
                            jsx("span", { children: it.label }),
                            jsx("span", {
                              style: {
                                marginLeft: "auto",
                                fontSize: "10px",
                                color: it.remaining === 0 ? "var(--ui-danger)" : "var(--ui-text-tertiary)",
                              },
                              children: fmtCount(it),
                            }),
                            it.status === "exhausted" && it.reset_at != null && it.remaining === 0
                              ? jsx("span", {
                                  style: { fontSize: "10px", color: "var(--ui-text-quaternary)" },
                                  children: "· блок",
                                })
                              : null,
                          ],
                        },
                        "row"
                      ),
                      jsx(
                        "button",
                        {
                          onClick: () => removeKey(it.id),
                          title: "Удалить ключ",
                          style: {
                            flex: "0 0 auto",
                            width: "20px",
                            height: "20px",
                            padding: 0,
                            borderRadius: "4px",
                            fontSize: "13px",
                            lineHeight: "1",
                            background: "transparent",
                            color: "var(--ui-text-tertiary)",
                            border: "none",
                            cursor: "pointer",
                          },
                          children: "×",
                        },
                        "del"
                      ),
                    ],
                  },
                  it.id
                )
              ),
              // Форма добавления ключа.
              jsxs("div", {
                style: {
                  display: "flex",
                  flexDirection: "column",
                  gap: "4px",
                  padding: "6px 8px 4px",
                  borderTop: "1px solid var(--ui-stroke-secondary)",
                  marginTop: "4px",
                },
                children: [
                  jsx("input", {
                    type: "text",
                    value: newLabel,
                    placeholder: "Название (необязательно)",
                    onChange: (e) => setNewLabel(e.target.value),
                    style: {
                      height: "24px",
                      padding: "0 6px",
                      borderRadius: "4px",
                      fontSize: "12px",
                      background: "transparent",
                      color: "inherit",
                      border: "1px solid var(--ui-stroke-secondary)",
                    },
                  }),
                  jsxs("div", {
                    style: { display: "flex", gap: "4px" },
                    children: [
                      jsx("input", {
                        type: "password",
                        value: newKey,
                        placeholder: "sk-or-...",
                        onChange: (e) => setNewKey(e.target.value),
                        style: {
                          flex: 1,
                          minWidth: 0,
                          height: "24px",
                          padding: "0 6px",
                          borderRadius: "4px",
                          fontSize: "12px",
                          background: "transparent",
                          color: "inherit",
                          border: "1px solid var(--ui-stroke-secondary)",
                        },
                      }),
                      jsx("button", {
                        onClick: addKey,
                        style: {
                          height: "24px",
                          padding: "0 8px",
                          borderRadius: "4px",
                          fontSize: "12px",
                          background: "var(--ui-accent)",
                          color: "var(--ui-text-primary)",
                          border: "none",
                          cursor: "pointer",
                        },
                        children: "Добавить",
                      }),
                    ],
                  }),
                  addErr
                    ? jsx("span", {
                        style: { color: "var(--ui-danger)", fontSize: "11px" },
                        children: addErr,
                      })
                    : null,
                  notice
                    ? jsx("span", {
                        style: { color: "var(--ui-text-tertiary)", fontSize: "11px" },
                        children: notice,
                      })
                    : null,
                ],
              }),
            ],
          }),
        ],
      }),
      err ? jsx("span", { style: { color: "var(--ui-danger)", fontSize: "11px" }, children: "⚠ " + err }) : null,
    ],
  });
}

export default {
  id: "key-switcher",
  name: "Key Switcher",
  defaultEnabled: true,
  register(ctx) {
    ctx.register({
      id: "key-switcher-dock",
      area: "composer.actions",
      order: 10,
      render: () => jsx(KeyDock, { ctx }),
    });
  },
};
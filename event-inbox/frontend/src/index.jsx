import { render } from "solid-js/web";
import {
  focusManager,
  QueryClient,
  QueryClientProvider,
} from "@tanstack/solid-query";
import "./styles.css";
import App from "./App.jsx";
import { api } from "./api";
import { setNetworkFieldDefs } from "./utils.js";

focusManager.setEventListener((handleFocus) => {
  const listener = () => handleFocus();
  window.addEventListener("visibilitychange", listener, false);
  window.addEventListener("focus", listener, false);
  return () => {
    window.removeEventListener("visibilitychange", listener);
    window.removeEventListener("focus", listener);
  };
});

const queryClient = new QueryClient({
  defaultOptions: {
    queries: {
      staleTime: 30_000,
      refetchOnWindowFocus: true,
      refetchOnReconnect: true,
      retry: false,
    },
  },
});

async function loadNetworkFields() {
  try {
    const data = await api.networkFields();
    if (Array.isArray(data?.fields)) setNetworkFieldDefs(data.fields);
  } catch {
    // Best effort: render with no network field metadata so the app still loads.
    setNetworkFieldDefs([]);
  }
}

loadNetworkFields().finally(() => {
  render(
    () => (
      <QueryClientProvider client={queryClient}>
        <App />
      </QueryClientProvider>
    ),
    document.getElementById("root")
  );
});

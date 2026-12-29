import { render } from "solid-js/web";
import {
  focusManager,
  QueryClient,
  QueryClientProvider,
} from "@tanstack/solid-query";
import "./styles.css";
import App from "./App.jsx";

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

render(
  () => (
    <QueryClientProvider client={queryClient}>
      <App />
    </QueryClientProvider>
  ),
  document.getElementById("root")
);

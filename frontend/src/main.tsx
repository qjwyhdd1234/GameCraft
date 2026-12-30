import React from "react";
import ReactDOM from "react-dom/client";
import "./styles.css";
import "./creator-tools.css";
import App from "./App";
import { ErrorBoundary } from "./components/ErrorBoundary";
import "./components/AgentMarkdown.css";
import "./components/AgentOutput.css";

ReactDOM.createRoot(document.getElementById("root")!).render(
  <React.StrictMode>
    <ErrorBoundary scope="app" label="GameCraft">
      <App />
    </ErrorBoundary>
  </React.StrictMode>
);

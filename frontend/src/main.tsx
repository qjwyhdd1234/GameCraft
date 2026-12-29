import React from "react";
import ReactDOM from "react-dom/client";
import "./styles.css";
import "./creator-tools.css";
import App from "./App";
import "./components/AgentMarkdown.css";
import "./components/AgentOutput.css";

ReactDOM.createRoot(document.getElementById("root")!).render(
  <React.StrictMode>
    <App />
  </React.StrictMode>
);

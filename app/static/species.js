"use strict";

window.createSpeciesPanel = function (run, proposal) {
  const panel = document.createElement("details");
  panel.className = "species-panel";
  panel.append(analysisNode("summary", "Experimental species estimate"));
  panel.append(analysisNode("p", "Tentative suggestions from a visual model. Names and visible traits can be wrong; this is not a confirmed identification.", "muted"));
  const button = analysisNode("button", "Estimate species", "secondary");
  button.type = "button";
  button.disabled = true;
  const status = analysisNode("p", "Runs only on click; about 5–6 seconds per crop in our small test, plus model loading.", "status");
  status.setAttribute("role", "status");
  const content = document.createElement("div");
  panel.append(button, status, content);
  const endpoint = "/api/analyses/" + run.id + "/proposals/" + proposal.proposal_id + "/species";
  let loading = false;
  let timer = null;
  let saved = null;

  function list(title, entries) {
    if (!entries?.length) return;
    content.append(analysisNode("p", title, "species-label"));
    const ul = document.createElement("ul");
    for (const entry of entries) ul.append(analysisNode("li", entry));
    content.append(ul);
  }

  function render(row) {
    saved = row;
    content.replaceChildren();
    button.hidden = row?.status === "completed";
    button.disabled = loading || row?.status === "running" || analysisBusy || !analysisConfig?.species_available;
    button.textContent = row?.status === "failed" ? "Retry estimate" : "Estimate species";
    if (row?.status === "running") {
      status.textContent = "Estimating… Loading the model can add time. You can leave this panel; the result will be saved.";
      return;
    }
    if (row?.status === "failed") {
      status.textContent = row.error;
      return;
    }
    if (!row) {
      status.textContent = !analysisConfig?.species_available ? "The experimental model is not available on this server yet."
        : analysisBusy ? "Another model job is running. Wait for it to finish."
        : "Runs only on click; about 5–6 seconds per crop in our small test, plus model loading.";
      return;
    }
    const result = row.result;
    status.textContent = "Saved experimental estimate · " + result.processing_seconds.toFixed(1) + " s inference (loading excluded).";
    content.append(analysisNode("p", "Context: Denmark assumed; depth unknown.", "muted"));
    list("Model-reported features (tentative)", result.visible_features);
    if (result.fish_visible !== true) content.append(analysisNode("p",
      result.fish_visible === false ? "The model did not identify a fish. Any suggestions below may refer to another organism."
        : "The model is unsure whether a fish is visible. Treat any suggestions below with caution."));
    if (!result.candidate_species.length) content.append(analysisNode("p", "No species suggestions were returned. Identification remains unresolved."));
    for (const candidate of result.candidate_species) {
      const item = document.createElement("div");
      item.className = "species-candidate";
      item.append(analysisNode("p", candidate.scientific_name + (candidate.common_name ? " · " + candidate.common_name : ""), "species-label"));
      item.append(analysisNode("p", "Suggested feature: " + candidate.supporting_feature));
      item.append(analysisNode("p", "To distinguish: " + candidate.feature_needed_to_distinguish));
      const region = { present: "Listed as present in the Denmark snapshot.", possible: "Listed as possible in the Denmark snapshot.",
        not_in_shortlist: "Outside the Denmark shortlist; this does not establish absence.", unverified: "Name not resolved in the local corpus." };
      item.append(analysisNode("p", region[candidate.denmark_record], "muted"));
      if (candidate.source_url) {
        const link = analysisNode("a", "FishBase name record");
        link.href = candidate.source_url;
        link.target = "_blank";
        link.rel = "noopener noreferrer";
        item.append(link);
      }
      content.append(item);
    }
    if (result.broader_group) content.append(analysisNode("p", "Tentative group: " + result.broader_group));
    list("Model-reported uncertainties", result.uncertainties);
    content.append(analysisNode("p", "Qwen3-VL-4B · FishBase " + result.corpus.version + ". A matching name record verifies the name, not this identification.", "muted"));
  }

  function poll() {
    clearTimeout(timer);
    if (panel.isConnected && panel.open && (saved?.status === "running" || analysisBusy)) timer = setTimeout(load, 1500);
  }

  async function load() {
    if (loading || !panel.isConnected || !panel.open) return;
    loading = true;
    button.disabled = true;
    try {
      const row = await analysisRequest(endpoint);
      if (!panel.isConnected) return;
      loading = false;
      render(row);
    } catch (error) {
      if (panel.isConnected) status.textContent = error.message;
    } finally {
      loading = false;
      button.disabled = saved?.status === "running" || analysisBusy || !analysisConfig?.species_available;
      poll();
    }
  }

  button.addEventListener("click", async () => {
    if (loading) return;
    loading = true;
    button.disabled = true;
    status.textContent = "Starting estimate…";
    try {
      const row = await analysisRequest(endpoint, { method: "POST" });
      if (!panel.isConnected) return;
      loading = false;
      render(row);
      refreshAnalysis();
    } catch (error) {
      if (panel.isConnected) status.textContent = error.message;
    } finally { loading = false; button.disabled = saved?.status === "running"; poll(); }
  });
  panel.addEventListener("toggle", () => { if (panel.open) load(); else clearTimeout(timer); });
  return panel;
};

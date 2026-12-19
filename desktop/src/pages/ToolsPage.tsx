import { Topbar, type TopbarSharedProps } from "../components/Topbar";

const examples = [
  ["GitHub MCP", "Look up issues, pull requests and repository history while working on code."],
  ["Figma MCP", "Refer to design frames and component details while implementing a screen."],
];

export function ToolsPage({ topbar }: { topbar: TopbarSharedProps }) {
  return (
    <>
      <Topbar {...topbar} pageTitle="Plugins / tools" />
      <main id="main" className="page-main">
        <div className="section-intro">
          <h2>MCP catalog</h2>
          <p>Examples only. Installation and account connections are unavailable.</p>
        </div>
        <section className="tools-grid" aria-label="Example MCP integrations">
          {examples.map(([title, detail]) => (
            <article className="tool-card" key={title}>
              <div className="tool-card-head">
                <h2 className="tool-card-title">{title}</h2>
                <span className="badge badge-muted">Example</span>
              </div>
              <p className="tool-card-detail">{detail}</p>
            </article>
          ))}
        </section>
      </main>
    </>
  );
}

import React from "react";
import { render } from "@testing-library/react";
import { MemoryRouter } from "react-router-dom";

/**
 * renderWithRouter — RTL render() helper that wraps the UI in a MemoryRouter
 * at the given initial route. Used by the view tests now that AlphaPoolView
 * and AlphaMiningView read state from useSearchParams / useLocation. Without
 * a Router context those hooks throw at mount.
 *
 * The default route is "/mining?tab=pool" because the bulk of the existing
 * AlphaPoolView tests target the Pool tab. Campaign-tab and other suites pass
 * an explicit `route` to override.
 *
 * @param {React.ReactElement} ui
 * @param {{route?: string}} [options]
 */
export function renderWithRouter(ui, { route = "/mining?tab=pool" } = {}) {
  return render(
    <MemoryRouter initialEntries={[route]}>{ui}</MemoryRouter>,
  );
}

export default renderWithRouter;

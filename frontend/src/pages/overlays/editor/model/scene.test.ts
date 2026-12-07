import { describe, expect, it } from "vitest";
import { POSTER_HREF } from "../../../../overlayEngineApi";
import { sceneMarkup } from "./scene";

const item = (original: boolean) => ({
  rating_key: "8586", title: "Moonlight", year: 2016, thumb: "/library/metadata/8586/thumb/7",
  svg: `<svg><image href="${POSTER_HREF}"/></svg>`, boxes: {}, original,
});

describe("sceneMarkup", () => {
  it("draws on the untouched original when the server has one, else on Plex's poster", () => {
    expect(sceneMarkup("My Movies", item(true))).toContain("/overlay-engine/libraries/My%20Movies/original/8586");
    expect(sceneMarkup("My Movies", item(false))).toContain("thumb%2F7");
    expect(sceneMarkup("My Movies", item(false))).not.toContain(POSTER_HREF);
  });
});

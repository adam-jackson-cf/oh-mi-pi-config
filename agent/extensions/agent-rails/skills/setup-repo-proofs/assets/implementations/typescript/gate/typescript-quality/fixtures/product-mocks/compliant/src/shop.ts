import { readFile } from "node:fs/promises";
import sinonish from "sinonish";
import { mockup } from "./mockup.ts";

const config = require("./config.json");
const recorder = { mock: (name: string): string => name };

recorder.mock("./db");
jest.fn();
vi.spyOn(console, "log");

export const shop = { readFile, sinonish, mockup, config };

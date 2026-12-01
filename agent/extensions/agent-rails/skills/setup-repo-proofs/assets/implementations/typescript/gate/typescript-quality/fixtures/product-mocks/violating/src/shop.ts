import sinon from "sinon";
import { mock } from "ts-mockito";
import td = require("testdouble");
import { createStub } from "sinon/lib/sinon/stub";
export { fn } from "jest-mock";

const proxyquire = require("proxyquire");
const mockRequire = await import("mock-require");

jest.mock("./db");
jest.doMock("./cache");
jest.unstable_mockModule("./queue", () => ({}));
vi.mock("./mailer");
vi.doMock("./clock");

export const tools = { sinon, mock, td, createStub, proxyquire, mockRequire };

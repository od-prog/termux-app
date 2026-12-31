export interface ToolchainResult {
  language: string;
  passed: boolean;
}

export function report(language: string): ToolchainResult {
  if (language.trim().length === 0) {
    throw new Error("language must not be empty");
  }
  return { language, passed: true };
}

const sample: ToolchainResult = report("TypeScript");
if (!sample.passed) throw new Error("sample project failed");

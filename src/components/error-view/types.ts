export type ErrorViewProps = {
  error: unknown;
  onRetry: () => void;
};

/** A failed request with everything needed to debug it, such as a GspError. */
export type RequestError = Error & {
  url: string;
  status: number | null;
  body: string;
};

/** Matched by shape so shared code never imports a Section's error class. */
export function isRequestError(error: unknown): error is RequestError {
  return (
    error instanceof Error &&
    typeof (error as RequestError).url === 'string' &&
    typeof (error as RequestError).body === 'string'
  );
}

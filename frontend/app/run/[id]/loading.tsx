export default function RunLoading() {
  return (
    <main className="mx-auto flex min-h-screen w-full max-w-7xl flex-col px-5 py-6 sm:px-8 lg:px-10">
      <section className="panel flex min-h-[70vh] items-center justify-center px-6 py-10">
        <div className="max-w-md space-y-4 text-center">
          <p className="eyebrow">Preparing Console</p>
          <h1 className="text-3xl font-black">Connecting to the live run...</h1>
          <p className="text-sm leading-7 text-muted">
            The console is loading the browser stream, current run state, and
            agent log feed.
          </p>
        </div>
      </section>
    </main>
  );
}

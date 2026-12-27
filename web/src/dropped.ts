// What is dragged over the page and dropped on it.

/** Whether files are dragged, not words or a link. */
export function carries(data: DataTransfer | null): boolean {
  return !!data?.types.includes("Files");
}

/** The files dropped, and the names of the folders among them: a folder comes as one of them, but cannot be read as a file. */
export function dropped(data: DataTransfer): { files: File[]; folders: string[] } {
  const files: File[] = [], folders: string[] = [];
  for (const item of data.items) {
    if (item.kind !== "file") continue;
    const entry = item.webkitGetAsEntry(), file = item.getAsFile();
    if (entry?.isDirectory) folders.push(entry.name);
    else if (file) files.push(file);
  }
  return { files, folders };
}

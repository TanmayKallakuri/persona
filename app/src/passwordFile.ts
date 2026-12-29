/** The phone's own file picker, for the password file the user exported. */

import { File } from 'expo-file-system';
import { Platform } from 'react-native';

/** The text of the file the user picked. Null: they closed the picker. Nothing is kept. */
export async function pickPasswordFile(): Promise<string | null> {
  const picked = await File.pickFileAsync();
  if (picked.canceled) return null;
  try {
    return await picked.result.text();
  } finally {
    // An iPhone hands over a copy of the file, in plain text: it goes at once. Elsewhere it
    // is the user's own file, and that is theirs to delete.
    if (Platform.OS === 'ios') picked.result.delete();
  }
}

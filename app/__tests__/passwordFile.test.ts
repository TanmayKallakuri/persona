import { File } from 'expo-file-system';
import { Platform } from 'react-native';

import { pickPasswordFile } from '../src/passwordFile';

jest.mock('expo-file-system', () => ({ File: { pickFileAsync: jest.fn() } }));

const picked = (text: () => Promise<string>) => {
  const file = { text: jest.fn(text), delete: jest.fn() };
  jest.mocked(File.pickFileAsync).mockResolvedValueOnce({ result: file, canceled: false } as never);
  return file;
};

afterEach(() => jest.restoreAllMocks());

test('an iPhone hands over a copy of the file: it is read and goes at once, also when it cannot be read', async () => {
  const good = picked(async () => 'made-up text');
  await expect(pickPasswordFile()).resolves.toBe('made-up text');
  expect(good.delete).toHaveBeenCalledTimes(1);
  const bad = picked(async () => { throw new Error('made-up failure'); });
  await expect(pickPasswordFile()).rejects.toThrow();
  expect(bad.delete).toHaveBeenCalledTimes(1);
});

test('on another phone the file is the user\u2019s own and stays', async () => {
  jest.replaceProperty(Platform, 'OS', 'android');
  const file = picked(async () => 'made-up text');
  await expect(pickPasswordFile()).resolves.toBe('made-up text');
  expect(file.delete).not.toHaveBeenCalled();
});

test('a closed picker gives nothing', async () => {
  jest.mocked(File.pickFileAsync).mockResolvedValueOnce({ result: null, canceled: true } as never);
  await expect(pickPasswordFile()).resolves.toBeNull();
});

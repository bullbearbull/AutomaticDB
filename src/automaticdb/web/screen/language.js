"use strict";

// 화면의 언어. 고르지 않았으면 브라우저의 언어를 따른다.

const LANGUAGE_KEY = "automaticdb.language";
const LANGUAGES = { ko: ["한국어", KO], en: ["English", EN] };

const chosenLanguage = localStorage.getItem(LANGUAGE_KEY);
const language = Object.hasOwn(LANGUAGES, chosenLanguage || "")
  ? chosenLanguage
  : navigator.language.toLowerCase().startsWith("ko")
    ? "ko"
    : "en";
const T = LANGUAGES[language][1];
document.documentElement.lang = language;

// 이미 그린 것까지 모두 바꾸려고 화면을 새로 연다.
function speak(next) {
  localStorage.setItem(LANGUAGE_KEY, next);
  location.reload();
}

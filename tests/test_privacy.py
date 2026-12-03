import unittest
from privacy import blocked, has_personal_data

class PrivacyTests(unittest.TestCase):
    def test_synthetic_names_addresses_and_domains(self):
        for text in ['Иванов Иван Иванович, подскажите условия поступления',
                     'иванов иван иванович', 'Иванов Иван', 'Иванов И. И.',
                     'Живу по адресу: улица Учебная, дом 1', 'ул. Учебная, д. 1',
                     'example.com', 'пример.рф', 'https://example.com', 'exa\u200bmple.com']:
            with self.subTest(text=text): self.assertTrue(blocked(text))
    def test_program_titles_codes_and_subjects_allowed(self):
        for text in ['Прикладная математика и информатика', 'МГТУ им. Н. Э. Баумана',
                     '01.03.02', '38.03.05', 'Бизнес-информатика', 'На каких направлениях изучают Python?',
                     'Математика и компьютерные науки', 'Какие баллы в 2025 году?']:
            with self.subTest(text=text): self.assertFalse(blocked(text))
    def test_sources_are_not_personal_data(self):
        self.assertFalse(has_personal_data('Источник: https://bmstu.ru/bachelor/majors'))

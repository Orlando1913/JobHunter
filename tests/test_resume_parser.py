from io import BytesIO
import unittest

from docx import Document
from pypdf import PdfReader, PdfWriter
from pypdf.generic import DecodedStreamObject, DictionaryObject, NameObject

from app.services.resume_parser import (
    ResumeParseError,
    ResumeTooLarge,
    UnsupportedResumeFormat,
    extract_resume_suggestions,
    extract_resume_text,
    MAX_RESUME_FILE_BYTES,
)


class ResumeParserTests(unittest.TestCase):
    def _pdf_with_text(self, text):
        writer = PdfWriter()
        page = writer.add_blank_page(width=300, height=300)
        font = writer._add_object(DictionaryObject({
            NameObject("/Type"): NameObject("/Font"),
            NameObject("/Subtype"): NameObject("/Type1"),
            NameObject("/BaseFont"): NameObject("/Helvetica"),
        }))
        page[NameObject("/Resources")] = DictionaryObject({
            NameObject("/Font"): DictionaryObject({NameObject("/F1"): font})
        })
        stream = DecodedStreamObject()
        stream.set_data(
            f"BT /F1 12 Tf 72 220 Td ({text}) Tj ET".encode("ascii")
        )
        page[NameObject("/Contents")] = writer._add_object(stream)
        content = BytesIO()
        writer.write(content)
        return content.getvalue()

    def test_extracts_profile_suggestions_from_docx(self):
        document = Document()
        document.add_paragraph(
            "Perfil: Desarrollador backend senior en Medellín. "
            "Experiencia con Python, FastAPI, PostgreSQL y Docker."
        )
        document.add_paragraph("Habilidades")
        document.add_paragraph("SQL, Git, AWS")
        content = BytesIO()
        document.save(content)

        suggestions = extract_resume_suggestions(
            "hoja-de-vida.docx",
            content.getvalue(),
        )

        self.assertIn("Desarrollador backend", suggestions["target_roles"])
        self.assertIn("Python", suggestions["skills"])
        self.assertIn("PostgreSQL", suggestions["skills"])
        self.assertEqual(suggestions["locations"], ["Medellín"])
        self.assertEqual(suggestions["seniority"], "Senior")

    def test_extracts_unlisted_skills_from_resume_sections(self):
        document = Document()
        document.add_paragraph("Perfil profesional: Analista financiera")
        document.add_paragraph("Habilidades técnicas")
        document.add_paragraph("Manejo de PowerPoint, Jira y SAP")
        document.add_paragraph("Experiencia laboral")
        document.add_paragraph("Liderazgo de equipos y coordinación de proyectos")
        content = BytesIO()
        document.save(content)

        suggestions = extract_resume_suggestions(
            "hoja-de-vida.docx",
            content.getvalue(),
        )

        self.assertIn("Analista financiero", suggestions["target_roles"])
        self.assertIn("PowerPoint", suggestions["skills"])
        self.assertIn("Jira", suggestions["skills"])
        self.assertIn("SAP", suggestions["skills"])
        self.assertNotIn("Liderazgo de equipos", suggestions["skills"])

    def test_extracts_profile_suggestions_from_pdf(self):
        suggestions = extract_resume_suggestions(
            "resume.pdf",
            self._pdf_with_text("Python backend developer in Medellin"),
        )

        self.assertIn("Python", suggestions["skills"])
        self.assertEqual(
            suggestions["target_roles"],
            ["Desarrollador backend"],
        )
        self.assertEqual(suggestions["locations"], ["Medellín"])

    def test_rejects_non_text_pdf(self):
        writer = PdfWriter()
        writer.add_blank_page(width=300, height=300)
        content = BytesIO()
        writer.write(content)

        with self.assertRaisesRegex(ResumeParseError, "texto seleccionable"):
            extract_resume_suggestions("hoja-de-vida.pdf", content.getvalue())

    def test_rejects_unsupported_format(self):
        with self.assertRaises(UnsupportedResumeFormat):
            extract_resume_text("hoja-de-vida.txt", b"Python developer")

    def test_rejects_oversized_file(self):
        with self.assertRaises(ResumeTooLarge):
            extract_resume_text(
                "hoja-de-vida.pdf",
                b"x" * (MAX_RESUME_FILE_BYTES + 1),
            )


if __name__ == "__main__":
    unittest.main()
